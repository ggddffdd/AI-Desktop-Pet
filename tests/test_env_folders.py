"""v0.56.1：环境快照必须带文件白名单的真实目录（2026-11-28 实录：桌面路径被拼错，改坏必红）。"""
import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import environment

ROOTS = [r"C:\Users\xyb\Desktop", r"D:\HuaweiMoveData\Users\xyb\Documents",
         r"C:\Users\xyb\Downloads", r"D:\HuaweiMoveData\Users\xyb\Documents\小伴输出"]


class EnvFolderTests(unittest.TestCase):
    def test_snapshot_contains_real_folders(self):
        with patch("app.file_ops.whitelist_roots", return_value=ROOTS):
            text = environment.snapshot(cpu_interval=0.01)
        self.assertIn(r"桌面=C:\Users\xyb\Desktop", text)
        self.assertIn(r"文档=D:\HuaweiMoveData\Users\xyb\Documents", text)
        self.assertIn(r"下载=C:\Users\xyb\Downloads", text)
        self.assertIn("小伴输出=", text)
        self.assertIn("原样使用", text)

    def test_same_source_as_safety_check(self):
        """路径必须来自 file_ops.whitelist_roots（安全检查用的那一份），不得另起一套。"""
        with patch("app.file_ops.whitelist_roots", return_value=["A", "B", "C", "D"]):
            line = environment._folder_lines()[0]
        self.assertIn("桌面=A", line)
        self.assertIn("小伴输出=D", line)

    def test_failure_degrades_silently(self):
        with patch("app.file_ops.whitelist_roots", side_effect=OSError("boom")):
            self.assertEqual(environment._folder_lines(), [])
            text = environment.snapshot(cpu_interval=0.01)
        self.assertNotIn("真实目录", text)
        self.assertIn("当前时间", text)


if __name__ == "__main__":
    unittest.main()
