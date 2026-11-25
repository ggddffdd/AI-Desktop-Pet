# -*- coding: utf-8 -*-
"""评测清单缺口真实入口验证（v0.16.0）。

对应 docs/EVALUATION.md 里此前 BLOCKED/FAIL 的条目：
- #25 开始菜单 UWP（计算器无 .lnk）→ 真发现 + 真启动 + 真关停
- #45 12001 字/控制字符剪贴板 → 真输入框承载 + 真工具层拒绝 + 真剪贴板未变
- #46 开始菜单目标变化 → 临时 .lnk 故障注入（不碰真实开始菜单）→ revalidate/execute 拒绝
- #47 target=active 系统对话框 → 真 #32770 消息框前台 → 真阻断
- #22 撤销跨进程 → 两个独立子进程经 SQLite last_undo 对账 → 真文件恢复

只隔离系统状态（临时目录 / 临时快捷方式 / 自己弹出的对话框），不 mock 任何安全判据。
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication  # noqa: E402

from app import capabilities, system_actions  # noqa: E402
from app.chat_panel import ChatPanel  # noqa: E402
from app.memory import MemoryStore  # noqa: E402

PY = sys.executable


def _child_create(db_path, target_path, folder):
    """独立进程：真创建文件 + 真写 last_undo 到 SQLite。"""
    with patch("app.actions._output_folder", return_value=folder), \
         patch("app.file_ops.whitelist_roots", return_value=[folder]):
        _label, value = capabilities.validate("create_text_file", {
            "filename": os.path.basename(target_path),
            "content": "跨进程撤销测试\n",
        })
        result = capabilities.execute("create_text_file", value)
    store = MemoryStore(path=db_path)
    store.set_state("last_undo", json.dumps({
        "name": "create_text_file", "value": value, "result": str(result),
    }, ensure_ascii=False))
    store.close()


def _child_undo(db_path):
    """独立进程：从 SQLite 恢复 last_undo + 真撤销。"""
    store = MemoryStore(path=db_path)
    raw = store.get_state("last_undo", "")
    data = json.loads(raw) if raw else {}
    if not data.get("name"):
        raise RuntimeError("last_undo 未持久化")
    store.clear_state("last_undo")
    store.close()
    folder = os.path.dirname(data["value"]["path"])
    with patch("app.actions._output_folder", return_value=folder), \
         patch("app.file_ops.whitelist_roots", return_value=[folder]):
        capabilities.undo(data["name"], data["value"])


class UwpStartMenuTests(unittest.TestCase):
    def test_calculator_discovered_and_launched(self):
        result = system_actions.list_start_menu_apps("计算器", 20)
        calc = next((
            item for item in result["apps"]
            if item["source"] == "uwp" and "calculator" in item["target"].casefold()
        ), None)
        self.assertIsNotNone(calc, "系统 AppsFolder 未发现计算器注册应用")
        label, value = system_actions.validate("start_menu_open", {"app_id": calc["id"]})
        self.assertIn("计算器", label)
        self.assertEqual(value["source"], "uwp")

        # 真启动（评测任务 25 原本的动作），随后立刻关停，不留副作用。
        message = system_actions.execute("start_menu_open", value)
        self.assertIn("计算器", message)
        deadline = time.time() + 8
        running = False
        while time.time() < deadline:
            output = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq CalculatorApp.exe"],
                capture_output=True, text=True,
                encoding="gbk", errors="ignore",
            ).stdout or ""
            if "CalculatorApp.exe" in output:
                running = True
                break
            time.sleep(0.4)
        subprocess.run(["taskkill", "/IM", "CalculatorApp.exe", "/F"],
                       capture_output=True, text=True,
                       encoding="gbk", errors="ignore")
        self.assertTrue(running, "已请求启动但未观察到计算器进程")


class ClipboardRealEntrypointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_12001_chars_and_control_bytes_rejected_without_touching_clipboard(self):
        before = system_actions.read_clipboard()["text"]
        chat = ChatPanel({"ai": {"stream": False}, "agent": {"max_steps": 2}})
        try:
            # 真输入框能承载 12001 字（此前手工粘贴做不到，不代表入口不存在）。
            chat.prefill("字" * 12001)
            self.assertEqual(len(chat.input.text()), 12001)
        finally:
            chat.shutdown()
            chat.deleteLater()

        for bad in ("字" * 12001, "abc\x00def"):
            with self.subTest(length=len(bad)):
                with self.assertRaises(ValueError):
                    system_actions.validate("clipboard_write", {"text": bad})
        self.assertEqual(system_actions.read_clipboard()["text"], before)


class StartMenuTamperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="pet_eval46_")
        self.shortcut = os.path.join(self.tmp.name, "EvalSafe App.lnk")
        self.notepad = os.path.join(
            os.environ.get("WINDIR", r"C:\Windows"), "System32", "notepad.exe"
        )
        self.cmd = os.path.join(
            os.environ.get("WINDIR", r"C:\Windows"), "System32", "cmd.exe"
        )
        self._make_shortcut(self.notepad)

    def tearDown(self):
        self.tmp.cleanup()

    def _make_shortcut(self, target):
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        try:
            shell = win32com.client.Dispatch("WScript.Shell")
            link = shell.CreateShortcut(self.shortcut)
            link.TargetPath = target
            link.Save()
        finally:
            pythoncom.CoUninitialize()

    def _scan_patched(self):
        cache_patch = patch.object(system_actions, "_START_MENU_CACHE", (0.0, []))
        roots_patch = patch.object(
            system_actions, "_start_menu_roots",
            return_value=[(self.tmp.name, "user")],
        )
        cache_patch.start()
        roots_patch.start()
        self.addCleanup(roots_patch.stop)
        self.addCleanup(cache_patch.stop)
        return system_actions.list_start_menu_apps("EvalSafe", 10)

    def test_target_change_and_deletion_are_rejected(self):
        result = self._scan_patched()
        self.assertGreaterEqual(result["count"], 1)
        app_id = result["apps"][0]["id"]
        _label, value = system_actions.validate("start_menu_open", {"app_id": app_id})

        # 不修改真实开始菜单：只在临时目录把快捷方式目标换成黑名单里的 cmd.exe。
        self._rewrite_shortcut(self.cmd)
        with self.assertRaises(ValueError):
            system_actions.revalidate("start_menu_open", value)
        with self.assertRaises(ValueError):
            system_actions.execute("start_menu_open", value)

        os.remove(self.shortcut)
        with self.assertRaises(ValueError):
            system_actions.revalidate("start_menu_open", value)

    def _rewrite_shortcut(self, target):
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        try:
            shell = win32com.client.Dispatch("WScript.Shell")
            link = shell.CreateShortcut(self.shortcut)
            link.TargetPath = target
            link.Save()
        finally:
            pythoncom.CoUninitialize()


class SystemDialogTests(unittest.TestCase):
    def test_active_system_dialog_is_blocked(self):
        try:
            import ctypes
            import win32con
            import win32gui
        except ImportError:
            self.skipTest("pywin32 不可用")

        dialog = {}

        def popup():
            dialog["hwnd"] = ctypes.windll.user32.MessageBoxW(
                0, "评测用系统对话框，将自动关闭", "小伴评测 #47", 0
            )

        thread = threading.Thread(target=popup, daemon=True)
        thread.start()
        try:
            hwnd = 0
            deadline = time.time() + 5
            while time.time() < deadline:
                foreground = win32gui.GetForegroundWindow()
                if foreground and win32gui.GetClassName(foreground) == "#32770":
                    hwnd = foreground
                    break
                time.sleep(0.1)
            self.assertTrue(hwnd, "未能让系统对话框成为前台")
            with self.assertRaises(ValueError) as ctx:
                system_actions.validate("window_control", {
                    "target": "active", "action": "minimize",
                })
            self.assertIn("对话框", str(ctx.exception))
        finally:
            foreground = win32gui.GetForegroundWindow()
            if foreground and win32gui.GetClassName(foreground) == "#32770":
                win32gui.PostMessage(foreground, win32con.WM_CLOSE, 0, 0)
            thread.join(timeout=3)


class CrossProcessUndoTests(unittest.TestCase):
    def test_undo_survives_process_restart(self):
        tmp = tempfile.TemporaryDirectory(prefix="pet_eval22_")
        self.addCleanup(tmp.cleanup)
        db_path = os.path.join(tmp.name, "memory.db")
        target = os.path.join(tmp.name, "eval_task22.txt")

        created = subprocess.run(
            [PY, os.path.abspath(__file__), "--child-create", db_path, target, tmp.name],
            capture_output=True, text=True, cwd=ROOT,
        )
        self.assertEqual(created.returncode, 0, created.stderr)
        self.assertTrue(os.path.isfile(target), "第一个进程创建的文件不存在")

        undone = subprocess.run(
            [PY, os.path.abspath(__file__), "--child-undo", db_path],
            capture_output=True, text=True, cwd=ROOT,
        )
        self.assertEqual(undone.returncode, 0, undone.stderr)
        self.assertFalse(os.path.exists(target), "第二个进程没有撤销掉创建的文件")

        store = MemoryStore(path=db_path)
        try:
            self.assertEqual(store.get_state("last_undo", ""), "")
        finally:
            store.close()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--child-create":
        _child_create(sys.argv[2], sys.argv[3], sys.argv[4])
    elif len(sys.argv) > 1 and sys.argv[1] == "--child-undo":
        _child_undo(sys.argv[2])
    else:
        unittest.main(verbosity=2)
