"""P1：用户可见的删除必须进回收站（可撤销），不能永久删除。

判据要点：
- clean_temp_files 与 undo create_text_file 两处都走 send2trash（改坏必红）；
- send2trash 失败时 fail closed，绝不退回 os.remove 永久删除；
- voice.py 的内部音频缓存是纯内部临时文件，保持 os.remove（不污染回收站）。
"""
import inspect
import os
import tempfile
import unittest
from unittest.mock import patch

from app import actions


class TrashDeleteTests(unittest.TestCase):
    def test_clean_temp_uses_send2trash(self):
        """清理临时文件走 send2trash 而非 os.remove。"""
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "old.tmp")
            with open(path, "wb") as output:
                output.write(b"x" * 128)
            info = os.lstat(path)
            manifest = {
                "root": folder,
                "files": [{
                    "path": path,
                    "size": info.st_size,
                    "mtime_ns": info.st_mtime_ns,
                    "device": info.st_dev,
                    "file_id": info.st_ino,
                }],
            }
            with patch("app.actions._trash_file") as trash, \
                 patch("app.actions.os.remove") as remove:
                actions.execute("clean_temp_files", manifest)
                trash.assert_called_once_with(path)
                remove.assert_not_called()

    def test_undo_uses_send2trash(self):
        """撤销创建文件时，删除走 send2trash 而非 os.remove。"""
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "created.txt")
            content = "小伴创建的内容"
            with open(path, "w", encoding="utf-8-sig", newline="") as output:
                output.write(content)
            with patch("app.actions._output_folder", return_value=folder), \
                 patch("app.actions._trash_file") as trash, \
                 patch("app.actions.os.remove") as remove:
                actions.undo("create_text_file", {"path": path, "content": content})
                trash.assert_called_once_with(path)
                remove.assert_not_called()

    def test_trash_helper_delegates_to_send2trash(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "x.tmp")
            with open(path, "wb") as output:
                output.write(b"x")
            with patch("send2trash.send2trash") as trash:
                actions._trash_file(path)
                trash.assert_called_once_with(path)

    def test_clean_temp_fail_closed_when_trash_unavailable(self):
        """回收站不可用时不静默退回永久删除——文件保留，计为跳过。"""
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "old.tmp")
            with open(path, "wb") as output:
                output.write(b"x" * 128)
            info = os.lstat(path)
            manifest = {
                "root": folder,
                "files": [{
                    "path": path,
                    "size": info.st_size,
                    "mtime_ns": info.st_mtime_ns,
                    "device": info.st_dev,
                    "file_id": info.st_ino,
                }],
            }
            with patch("app.actions._trash_file", side_effect=OSError("回收站不可用")), \
                 patch("app.actions.os.remove") as remove:
                result = actions.execute("clean_temp_files", manifest)
                remove.assert_not_called()
            self.assertTrue(os.path.exists(path), "回收站失败时文件必须保留")
            self.assertIn("跳过 1", result)
            self.assertIn("移入回收站失败", result)

    def test_undo_fail_closed_when_trash_unavailable(self):
        """撤销时回收站失败要报错并保留文件，绝不永久删除。"""
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "created.txt")
            content = "content"
            with open(path, "w", encoding="utf-8-sig", newline="") as output:
                output.write(content)
            with patch("app.actions._output_folder", return_value=folder), \
                 patch("app.actions._trash_file", side_effect=OSError("回收站不可用")), \
                 patch("app.actions.os.remove") as remove:
                with self.assertRaises(RuntimeError):
                    actions.undo("create_text_file", {"path": path, "content": content})
                remove.assert_not_called()
            self.assertTrue(os.path.exists(path), "撤销失败时文件必须保留")


class InternalTempCacheTests(unittest.TestCase):
    def test_voice_cache_still_uses_os_remove(self):
        """edge-tts 输出的内部 mp3 缓存不是用户文件，保持永久删除不进回收站。"""
        from app import voice

        source = inspect.getsource(voice.EdgeTtsWorker.run)
        self.assertIn("os.remove(path)", source, "内部音频缓存应继续直删")
        self.assertNotIn("send2trash", source, "内部音频缓存不应进回收站")


if __name__ == "__main__":
    unittest.main()
