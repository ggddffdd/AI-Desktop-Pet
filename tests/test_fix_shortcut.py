# -*- coding: utf-8 -*-
"""v0.45.0：tools/fix_shortcut.py（打包后校正桌面快捷方式）。

背景：读快捷方式原来走 WScript.Shell，在本机抛 Win32 异常，自愈从未生效；
且一旦生效会把用户自定义图标重置成 EXE 自带图标。
"""
import contextlib
import importlib.util
import io
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _load():
    spec = importlib.util.spec_from_file_location(
        "pet_fix_shortcut", ROOT / "tools" / "fix_shortcut.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FS = _load()
T = "tests.test_fix_shortcut"


class FakeShortcutTests(unittest.TestCase):
    """用假的读写函数验证流程分支；不碰桌面上的真实快捷方式。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pet_lnk_test_")
        self.exe = os.path.join(self.tmp, "dist", "AI-Desktop-Pet", "AI-Desktop-Pet.exe")
        os.makedirs(os.path.dirname(self.exe))
        Path(self.exe).write_bytes(b"MZ-fake")
        self.lnk = os.path.join(self.tmp, "pet.lnk")
        self.original = b"LNK-ORIGINAL-BYTES"
        Path(self.lnk).write_bytes(self.original)
        self.state = {"target": "", "workdir": "", "writes": 0, "restore": []}
        self.out = io.StringIO()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, target, workdir, effective=None):
        """effective = 改写后读回的 (目标, 工作目录)；默认表示改写生效。"""
        self.state.update(target=target, workdir=workdir)
        effective = effective or (
            self.exe, os.path.dirname(self.exe),
        )

        def fake_read(_path):
            return self.state["target"], self.state["workdir"]

        def fake_write(path, exe, workdir):
            self.state["writes"] += 1
            self.state["target"], self.state["workdir"] = effective
            Path(path).write_bytes(b"LNK-REWRITTEN")

        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(FS, "DESKTOP_LNK", self.lnk))
            stack.enter_context(patch.object(FS, "NEW_EXE", self.exe))
            stack.enter_context(patch.object(FS, "ROOT", self.tmp))
            stack.enter_context(patch.object(FS, "read_target", fake_read))
            stack.enter_context(patch.object(FS, "write_target", fake_write))
            stack.enter_context(contextlib.redirect_stdout(self.out))
            code = FS.main()
        return code

    def _backups(self):
        d = os.path.join(self.tmp, "dist")
        return sorted(f for f in os.listdir(d) if ".bak-" in f) if os.path.isdir(d) else []

    def test_already_correct_does_not_write_or_backup(self):
        code = self._run(self.exe.upper(), os.path.dirname(self.exe) + "\\")
        self.assertEqual(code, 0)
        self.assertEqual(self.state["writes"], 0)
        self.assertEqual(Path(self.lnk).read_bytes(), self.original)
        self.assertEqual(self._backups(), [])

    def test_stale_target_is_backed_up_and_repaired(self):
        stale = os.path.join(self.tmp, "dist", "AI-Desktop-Pet.old-20261124-014758", "AI-Desktop-Pet.exe")
        code = self._run(stale, os.path.dirname(stale))
        self.assertEqual(code, 0)
        self.assertEqual(self.state["writes"], 1)
        self.assertEqual(self.state["target"], self.exe)
        self.assertEqual(self.state["workdir"], os.path.dirname(self.exe))
        self.assertEqual(Path(self.lnk).read_bytes(), b"LNK-REWRITTEN")
        self.assertEqual(len(self._backups()), 1)
        self.assertIn("已指向新 EXE", self.out.getvalue())

    def test_wrong_workdir_only_is_repaired(self):
        code = self._run(self.exe, os.path.join(self.tmp, "somewhere-else"))
        self.assertEqual(code, 0)
        self.assertEqual(self.state["writes"], 1)
        self.assertEqual(self.state["workdir"], os.path.dirname(self.exe))

    def test_failed_rewrite_restores_original_bytes(self):
        stale = os.path.join(self.tmp, "old", "AI-Desktop-Pet.exe")
        code = self._run(stale, "old", effective=(stale, "old"))
        self.assertEqual(code, 1)
        self.assertEqual(Path(self.lnk).read_bytes(), self.original)
        self.assertIn("失败已还原备份", self.out.getvalue())

    def test_readback_target_mismatch_is_restored(self):
        stale = os.path.join(self.tmp, "old", "AI-Desktop-Pet.exe")
        code = self._run(stale, "old", effective=(stale, os.path.dirname(self.exe)))
        self.assertEqual(code, 1)
        self.assertEqual(Path(self.lnk).read_bytes(), self.original)

    def test_readback_workdir_mismatch_is_restored(self):
        stale = os.path.join(self.tmp, "old", "AI-Desktop-Pet.exe")
        code = self._run(stale, "old", effective=(self.exe, "old"))
        self.assertEqual(code, 1)
        self.assertEqual(Path(self.lnk).read_bytes(), self.original)

    def test_empty_target_is_treated_as_stale(self):
        code = self._run("", "")
        self.assertEqual(code, 0)
        self.assertEqual(self.state["writes"], 1)


class RealShellLinkTests(unittest.TestCase):
    """真库测试：pywin32 IShellLinkW 读出刚写下的临时 .lnk（不碰桌面）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pet_lnk_real_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_read_target_reads_what_was_written(self):
        try:
            import pythoncom  # noqa: F401
            import win32com.shell.shell  # noqa: F401
        except ImportError:
            self.skipTest("pywin32 未安装")
        exe = os.path.join(self.tmp, "目标 程序.exe")
        Path(exe).write_bytes(b"MZ-fake")
        lnk = os.path.join(self.tmp, "快捷方式.lnk")
        workdir = self.tmp
        FS.write_target(lnk, exe, workdir)
        target, read_workdir = FS.read_target(lnk)
        self.assertEqual(os.path.normcase(target), os.path.normcase(exe))
        self.assertEqual(os.path.normcase(read_workdir), os.path.normcase(workdir))
        self.assertTrue(FS.target_is_correct(target, read_workdir, exe, workdir))
        self.assertFalse(FS.target_is_correct(target, read_workdir + "\\x", exe, workdir))


class SourceGuardTests(unittest.TestCase):
    def test_reader_does_not_use_wscript_shell(self):
        src = (ROOT / "tools" / "fix_shortcut.py").read_text(encoding="utf-8")
        self.assertNotIn("Dispatch(", src)
        self.assertNotIn("WScript.Shell", src.split('"""', 2)[2])

    def test_build_calls_shortcut_fixer_after_packaging(self):
        src = (ROOT / "build.ps1").read_text(encoding="utf-8", errors="replace")
        self.assertIn("tools\\fix_shortcut.py", src)
        self.assertGreater(
            src.index("$shortcutFix"), src.index("inherit_config.py")
        )


if __name__ == "__main__":
    unittest.main()
