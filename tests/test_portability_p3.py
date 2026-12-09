# -*- coding: utf-8 -*-
"""P3 三条判据：跨平台剥路径 / 日志标签动态行号 / 原生快照非 Windows 可移植。

纪律：
- 剥路径：真调用 `_basename_any`，喂两种分隔符；并验证 `suggest_candidates`
  的 add() 真走它（改回 os.path.basename 必须红）。
- 日志标签：真触发一次 `_log_swallowed`，断言日志里的行号 == 调用方真实行号；
  静态断言 main.py 里再无写死的 `_log_swallowed("main.py:<数字>"...)`。
- 可移植性：干净子进程用 meta_path 拦掉 ctypes.wintypes 模拟非 Windows，
  断言 `from app import proc_snapshot` 不炸、snapshot() 返回 None 走回退。
"""
import ast
import os
import pathlib
import re
import subprocess
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import app_catalog, proc_snapshot  # noqa: E402


class BasenameAnyTests(unittest.TestCase):
    """候选剥路径不随平台变。"""

    def test_both_separators_are_stripped(self):
        for raw in (r"D:\apps\扣子.exe", "D:/apps/扣子.exe", r"D:\apps/扣子.exe"):
            with self.subTest(raw=raw):
                self.assertEqual(app_catalog._basename_any(raw), "扣子.exe")

    def test_basename_any_never_calls_os_path(self):
        """平台无关判据：即便在 Windows（os.path.basename 也切 \\），
        也不许借道 os.path.basename——换平台后行为才会变。改回它必须红。"""
        with mock.patch.object(app_catalog.os.path, "basename",
                               side_effect=AssertionError("借道了 os.path.basename")):
            self.assertEqual(app_catalog._basename_any(r"D:\apps\扣子.exe"), "扣子.exe")

    def test_suggest_candidates_uses_portable_basename(self):
        """add() 必须走 _basename_any——改回 os.path.basename 这条必须红。"""
        with mock.patch.object(app_catalog, "_basename_any", side_effect=RuntimeError("touched")):
            with self.assertRaises(RuntimeError):
                app_catalog.suggest_candidates("扣", entries=[r"D:\apps\扣子.exe"])

    def test_candidates_never_include_paths_either_separator(self):
        """回归既有护栏：两种风格的路径都不泄露进候选。"""
        with mock.patch.object(app_catalog, "_installed_names",
                               return_value=[r"C:\Program Files\豆包.exe",
                                             "/usr/local/bin/豆包"]):
            found = app_catalog.suggest_candidates("豆", entries=[])
        self.assertTrue(found)
        for item in found:
            self.assertNotIn("\\", item)
            self.assertNotIn("/", item)


class SwallowLabelTests(unittest.TestCase):
    """吞异常日志的标签行号现场取，不写死。"""

    def test_log_label_carries_real_caller_line(self):
        import main
        # 不假设 handler 数量：全量里 v1.0.19 的判据会故意装 handler 验证
        # install，那是它的职责。本条只验「标签行号现场取」这一件事。
        with mock.patch.object(main._swallow_logger, "warning") as w:
            main._log_swallowed("probe_label")  # <-- 本行行号即期望
            expected_line = sys._getframe().f_lineno - 1
        self.assertEqual(w.call_count, 1)
        label = w.call_args[0][1]
        self.assertIn("test_portability_p3.py:%d probe_label" % expected_line, label,
                      "日志标签行号必须等于真实调用行：%r" % label)

    def test_no_hardcoded_line_in_swallow_labels(self):
        """main.py 里所有 _log_swallowed 实参不得含 main.py:<数字>。"""
        src = (ROOT / "main.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        bad = []
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "_log_swallowed" and node.args):
                continue
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                if re.search(r"main\.py:\d+", arg.value):
                    bad.append((node.lineno, arg.value))
        self.assertEqual(bad, [], "仍有写死行号的标签：%s" % bad)

    def test_swallow_label_uses_inspect_not_literal(self):
        """_log_swallowed 必须现场取调用帧，不能退回拼死字符串。"""
        import inspect
        import main
        src = inspect.getsource(main._log_swallowed)
        self.assertIn("currentframe", src, "行号必须现场取，不许写死")
        self.assertIn("f_lineno", src)


class NonWindowsPortabilityTests(unittest.TestCase):
    """原生快照模块在非 Windows 也能导入并安静降级。"""

    def test_no_wintypes_imports_and_degrades(self):
        # 干净子进程 + meta_path 拦截，模拟非 Windows 缺失 ctypes.wintypes。
        code = r'''
import sys, ctypes
# 模拟非 Windows：抹掉 ctypes.wintypes 模块与属性，使 from-import 真失败。
for k in list(sys.modules):
    if k == "ctypes.wintypes" or k.startswith("app.proc_snapshot"):
        del sys.modules[k]
if hasattr(ctypes, "wintypes"):
    del ctypes.wintypes
_real_import = __import__
def guard(name, *a, **kw):
    fromlist = a[2] if len(a) > 2 and a[2] else ()
    if name == "ctypes.wintypes" or (name == "ctypes" and "wintypes" in fromlist):
        raise ImportError("simulated non-Windows")
    return _real_import(name, *a, **kw)
import builtins
builtins.__import__ = guard
from app import proc_snapshot as p
assert p.wintypes is None, "wintypes 应为 None"
assert p.available() is False, "无 wintypes 时必须不可用"
assert p.snapshot() is None, "无 wintypes 时必须返回 None 走回退"
print("OK")
'''
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        p = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), env=env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0,
                         "非 Windows 模拟下导入/降级失败：%s" % (p.stderr[-600:]))
        self.assertIn("OK", p.stdout)

    def test_build_rejects_missing_wintypes(self):
        """_build() 必须在 wintypes 缺失时直接放弃，不尝试构造结构体。"""
        with mock.patch.object(proc_snapshot, "wintypes", None), \
                mock.patch.object(proc_snapshot, "_tried", False), \
                mock.patch.object(proc_snapshot, "_ntdll", None):
            self.assertFalse(proc_snapshot._build())
            self.assertIsNone(proc_snapshot._ntdll)


if __name__ == "__main__":
    unittest.main()
