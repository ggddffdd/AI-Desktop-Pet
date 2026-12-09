# -*- coding: utf-8 -*-
"""工具层残留两条（知微工单 2026-12-09，基线 dea0596）：

1. 原生快照 4 条测试在非 Windows 上应是 SKIPPED 而不是 FAILED；
   条件必须是 proc_snapshot.available()——不许改成无条件 skip
   （那样 Windows 上也不跑，等于用跳过换绿灯）。
2. environment.psutil 不能跟 win32 捆在同一个 try 里：
   非 Windows 上 win32gui 先抛 ImportError 会连带跳过 psutil，
   模块上连名字都没有，判据打桩就 AttributeError。
   拆开后：win32 缺失但 psutil 可用 → psutil 真绑定、_WIN=False；
   psutil 也缺失 → psutil=None、_WIN 仍 False，绝不 NameError。

纪律：真调用 + 真子进程模拟导入，不靠源码字符串；期望值不由被测方算。
"""
import ast
import os
import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import environment, proc_snapshot  # noqa: E402


def _subprocess_import(scenario):
    """干净子进程里模拟不同导入失败场景，返回 (rc, stdout, stderr)。"""
    code = r'''
import sys, builtins
for k in list(sys.modules):
    if k.startswith("app.environment") or k in ("win32gui", "win32process", "psutil"):
        del sys.modules[k]
_real = __import__
SCENARIO = "__SCENARIO__"
def guard(name, *a, **kw):
    if SCENARIO in ("no_win32", "no_psutil"):
        if name in ("win32gui", "win32process"):
            raise ImportError("simulated non-Windows win32")
    if SCENARIO == "no_psutil" and name == "psutil":
        raise ImportError("simulated missing psutil")
    return _real(name, *a, **kw)
builtins.__import__ = guard
from app import environment as e
print("WIN=%s" % e._WIN)
print("PSUTIL=%s" % ("None" if e.psutil is None else "module"))
print("DISK_PARTITIONS=%s" % hasattr(e.psutil, "disk_partitions"))
'''.replace("__SCENARIO__", scenario)
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    p = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), env=env,
                       capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout, p.stderr


def _skip_decorator_names(method):
    """取 unittest skip 装饰器的源码片段（AST，不查裸字符串md5）。"""
    src = pathlib.Path(method.__code__.co_filename).read_text(encoding="utf-8")
    tree = ast.parse(src)
    out = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == method.__name__:
            for dec in node.decorator_list:
                out.append(ast.dump(dec))
    return out


class SnapshotSkipTests(unittest.TestCase):
    """第一条：4 条快照测试平台相关跳过，不许无条件 skip。"""

    NAMES = (
        ("SnapshotTests", "test_snapshot_returns_real_processes"),
        ("SnapshotTests", "test_snapshot_is_read_only"),
        ("TopProcessesTests", "test_fast_path_result_shape_and_order"),
        ("TopProcessesTests", "test_with_pid_fast_path_carries_real_pid"),
    )

    @unittest.skipUnless(proc_snapshot.available(), "原生快照仅 64 位 Windows 可用")
    def test_windows_runs_all_four_for_real(self):
        """Windows 真机：4 条不许被跳过（真跑通过由 test_perf_v118 自身覆盖）。"""
        import importlib
        import tests.test_perf_v118 as mod
        importlib.reload(mod)
        for cls_name, meth in self.NAMES:
            with self.subTest(test=meth):
                case = getattr(getattr(mod, cls_name), meth)
                self.assertFalse(getattr(case, "__unittest_skip__", False),
                                 "%s 在 Windows 上不许被跳过" % meth)

    def test_four_tests_have_skip_unless_available(self):
        """每条都必须挂 skipUnless(proc_snapshot.available(), ...)。"""
        import tests.test_perf_v118 as mod
        for cls_name, meth in self.NAMES:
            with self.subTest(test=meth):
                case = getattr(getattr(mod, cls_name), meth)
                # skip 装饰器会设置 __unittest_skip__ 或 __unittest_skip_why__
                # 但条件满足时不设置。所以查源码 AST 的装饰器结构。
                decs = _skip_decorator_names(case)
                self.assertTrue(decs, "%s 缺 skip 装饰器" % meth)
                self.assertTrue(
                    any("skipUnless" in d and "available" in d for d in decs),
                    "%s 的跳过条件必须是 proc_snapshot.available()：%s" % (meth, decs))

    def test_all_four_really_skip_when_unavailable(self):
        """import 前把 available 置 False，4 条必须真 SKIPPED、零 failure。"""
        import importlib
        import io
        from app import proc_snapshot as ps
        original = ps.available
        try:
            ps.available = lambda: False
            import tests.test_perf_v118 as mod
            importlib.reload(mod)
            suite = unittest.TestSuite(
                getattr(mod, cls)(meth) for cls, meth in self.NAMES
            )
            result = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(suite)
            self.assertEqual(result.testsRun, 4)
            self.assertEqual(len(result.skipped), 4,
                             "非 Windows 上 4 条应全跳过，实得 %d" % len(result.skipped))
            self.assertEqual(len(result.failures), 0)
            self.assertEqual(len(result.errors), 0)
            for _, reason in result.skipped:
                self.assertIn("Windows", reason)
        finally:
            ps.available = original
            import tests.test_perf_v118 as mod
            importlib.reload(mod)  # 恢复后重载，避免污染后续测试

    def test_skipped_reason_mentions_windows(self):
        """跳过原因要写明平台限制，便于验收时一眼定性。"""
        src = pathlib.Path(ROOT / "tests" / "test_perf_v118.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        reasons = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr == "skipUnless" and len(node.args) >= 2:
                reason = node.args[1]
                if isinstance(reason, ast.Constant):
                    reasons.append(reason.value)
        self.assertEqual(len(reasons), 4, "应有 4 条 skipUnless：%s" % reasons)
        for reason in reasons:
            self.assertIn("Windows", reason)


class PsutilImportTests(unittest.TestCase):
    """第二条：psutil 独立导入，名字一定绑定，_WIN 语义不变。"""

    def test_win32_missing_but_psutil_present_binds_psutil(self):
        rc, out, err = _subprocess_import("no_win32")
        self.assertEqual(rc, 0, err[-600:])
        self.assertIn("WIN=False", out)
        self.assertIn("PSUTIL=module", out)
        self.assertIn("DISK_PARTITIONS=True", out,
                      "psutil 必须真绑定、判据能打桩 disk_partitions")

    def test_psutil_missing_sets_none_not_nameerror(self):
        rc, out, err = _subprocess_import("no_psutil")
        self.assertEqual(rc, 0, err[-600:])
        self.assertIn("WIN=False", out)
        self.assertIn("PSUTIL=None", out, "psutil 装不上必须置 None，不是 NameError")

    def test_win_flag_unchanged_on_windows(self):
        """Windows 真机：_WIN 仍 True，psutil 真模块（语义零变化）。"""
        if not hasattr(sys.modules.get("win32gui"), "GetForegroundWindow"):
            self.skipTest("非 Windows 不验 _WIN=True")
        self.assertIs(environment._WIN, True)
        self.assertIsNotNone(environment.psutil)
        self.assertTrue(hasattr(environment.psutil, "disk_partitions"))

    def test_recycle_bin_still_degrades_when_partitions_fail(self):
        """拆导入不能改坏生产降级路径：分区读取失败只记 errors 不抛。"""
        from unittest import mock
        if environment.psutil is None:
            self.skipTest("psutil 未安装")
        with mock.patch.object(environment.psutil, "disk_partitions",
                               side_effect=RuntimeError("boom")):
            result = environment.recycle_bin_usage()
        self.assertIn("partitions", result["errors"])
        self.assertFalse(result["armed_cleanup"])


if __name__ == "__main__":
    unittest.main()
