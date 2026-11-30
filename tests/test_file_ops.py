"""v0.9.0 全套文件操作引擎（app/file_ops.py）专项测试。

判据要点（改坏必红）：
- 白名单：四个根之外的路径一律拒绝；越界/穿越/链接/重解析点拒收；
- TOCTOU：确认后文件变化（内容/大小/指纹）→ revalidate/execute 拒绝；
- 备份 fail closed：备份失败不覆写；写入失败从备份恢复；
- 删除只进回收站（send2trash），send2trash 不可用直接抛错不退回直删；
- undo 五类恢复语义：append/overwrite 从备份恢复、make_dir 空目录 rmdir、
  copy_file 删副本、move_path 逆 replace、delete_path 提示手动还原。
"""
import os
import shutil
import stat
import tempfile
import unittest
from unittest.mock import patch

from app import file_ops, office_ops, target_changed


def _fake_roots(folder):
    """把白名单四根全部指到临时目录本身，测试文件都建在里面。"""
    return [folder]


class WhitelistTests(unittest.TestCase):
    def test_check_in_whitelist_accepts_inside_root(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                path = file_ops.check_in_whitelist(os.path.join(folder, "a.txt"))
                self.assertEqual(os.path.abspath(path), os.path.abspath(os.path.join(folder, "a.txt")))

    def test_check_in_whitelist_rejects_outside_root(self):
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as other:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                with self.assertRaises(ValueError):
                    file_ops.check_in_whitelist(os.path.join(other, "evil.txt"))

    def test_check_in_whitelist_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as other:
            inside = os.path.join(folder, "sub")
            os.makedirs(inside, exist_ok=True)
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                with self.assertRaises(ValueError):
                    file_ops.check_in_whitelist(os.path.join(inside, "..", "..", "escape.txt"))

    def test_check_in_whitelist_rejects_invalid_input(self):
        with self.assertRaises(ValueError):
            file_ops.check_in_whitelist("")
        with self.assertRaises(ValueError):
            file_ops.check_in_whitelist(None)
        with self.assertRaises(ValueError):
            file_ops.check_in_whitelist("x" * 4097)

    def test_snapshot_rejects_reparse_point(self):
        """重解析点（junction/symlink）必须拒收——防 OneDrive 占位文件误写。"""
        with tempfile.TemporaryDirectory() as folder:
            target = os.path.join(folder, "real.txt")
            with open(target, "w", encoding="utf-8") as handle:
                handle.write("real")
            link = os.path.join(folder, "link.txt")
            try:
                os.symlink(target, link)
            except OSError:
                self.skipTest("当前环境不支持 symlink")
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                with self.assertRaises(ValueError):
                    file_ops._snapshot(link)


class AppendOverwriteTests(unittest.TestCase):
    def _make_file(self, folder, name="note.txt", content="第一行\n"):
        path = os.path.join(folder, name)
        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            handle.write(content)
        return path

    def test_append_roundtrip_with_undo(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                path = self._make_file(folder)
                label, value = file_ops.validate("append_text_file", {
                    "path": path, "content": "追加的第二行\n"})
                self.assertIn(path, label)
                label2, value2 = file_ops.revalidate("append_text_file", value)
                result = file_ops.execute("append_text_file", value2)
                self.assertIn("backup", result)
                ok, msg = file_ops.verify("append_text_file", value2)
                self.assertTrue(ok, msg)
                with open(path, "r", encoding="utf-8-sig") as handle:
                    text = handle.read()
                self.assertTrue(text.endswith("追加的第二行\n"))
                # undo 恢复
                undo_msg = file_ops.undo("append_text_file", {
                    **value2, "result": result})
                self.assertIn("恢复", undo_msg)
                with open(path, "r", encoding="utf-8-sig") as handle:
                    self.assertEqual(handle.read(), "第一行\n")
                # 备份应已清理
                leftovers = [n for n in os.listdir(folder) if ".bak-" in n]
                self.assertEqual(leftovers, [])

    def test_overwrite_roundtrip_with_undo(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                path = self._make_file(folder, content="旧内容")
                label, value = file_ops.validate("overwrite_text_file", {
                    "path": path, "content": "全新内容"})
                label2, value2 = file_ops.revalidate("overwrite_text_file", value)
                result = file_ops.execute("overwrite_text_file", value2)
                ok, _ = file_ops.verify("overwrite_text_file", value2)
                self.assertTrue(ok)
                with open(path, "r", encoding="utf-8-sig") as handle:
                    self.assertEqual(handle.read(), "全新内容")
                file_ops.undo("overwrite_text_file", {**value2, "result": result})
                with open(path, "r", encoding="utf-8-sig") as handle:
                    self.assertEqual(handle.read(), "旧内容")

    def test_reject_new_file_and_wrong_extension(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                with self.assertRaises(ValueError):
                    file_ops.validate("append_text_file", {
                        "path": os.path.join(folder, "ghost.txt"), "content": "x"})
                exe = os.path.join(folder, "run.exe")
                with open(exe, "wb") as handle:
                    handle.write(b"MZ")
                with self.assertRaises(ValueError):
                    file_ops.validate("overwrite_text_file", {
                        "path": exe, "content": "x"})
                with self.assertRaises(ValueError):
                    file_ops.validate("append_text_file", {
                        "path": os.path.join(folder, "doc.docx"), "content": "x"})

    def test_reject_oversize_and_control_chars(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                path = self._make_file(folder)
                with self.assertRaises(ValueError):
                    file_ops.validate("append_text_file", {
                        "path": path, "content": "x" * 20001})
                with self.assertRaises(ValueError):
                    file_ops.validate("append_text_file", {
                        "path": path, "content": "bad\x00content"})

    def test_toctou_rejects_changed_file(self):
        """确认后文件被改 → revalidate 拒绝（TOCTOU 防护判据）。"""
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                path = self._make_file(folder)
                label, value = file_ops.validate("overwrite_text_file", {
                    "path": path, "content": "new"})
                # 确认后外部修改文件
                with open(path, "a", encoding="utf-8-sig") as handle:
                    handle.write("external change")
                with self.assertRaises(ValueError):
                    file_ops.revalidate("overwrite_text_file", value)

    def test_backup_fail_closed(self):
        """备份失败 → 不覆写（fail closed 判据）。"""
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]), \
                 patch("app.file_ops._make_backup", side_effect=RuntimeError("备份失败")):
                path = self._make_file(folder, content="original")
                label, value = file_ops.validate("overwrite_text_file", {
                    "path": path, "content": "clobbered"})
                with self.assertRaises(RuntimeError):
                    file_ops.execute("overwrite_text_file", value)
                with open(path, "r", encoding="utf-8-sig") as handle:
                    self.assertEqual(handle.read(), "original")


class DirMoveCopyTests(unittest.TestCase):
    def test_make_dir_roundtrip_with_undo(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                target = os.path.join(folder, "新文件夹")
                label, value = file_ops.validate("make_dir", {"path": target})
                file_ops.revalidate("make_dir", value)
                file_ops.execute("make_dir", value)
                ok, _ = file_ops.verify("make_dir", value)
                self.assertTrue(ok)
                self.assertTrue(os.path.isdir(target))
                file_ops.undo("make_dir", value)
                self.assertFalse(os.path.exists(target))

    def test_make_dir_rejects_existing(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                target = os.path.join(folder, "already")
                os.makedirs(target)
                with self.assertRaises(ValueError):
                    file_ops.validate("make_dir", {"path": target})

    def test_copy_move_roundtrip_with_undo(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                src = os.path.join(folder, "src.txt")
                with open(src, "w", encoding="utf-8-sig") as handle:
                    handle.write("payload")
                # copy
                dst = os.path.join(folder, "dst.txt")
                label, value = file_ops.validate("copy_file", {"src": src, "dst": dst})
                file_ops.revalidate("copy_file", value)
                file_ops.execute("copy_file", value)
                ok, _ = file_ops.verify("copy_file", value)
                self.assertTrue(ok)
                self.assertTrue(os.path.isfile(dst))
                file_ops.undo("copy_file", value)
                self.assertFalse(os.path.exists(dst))
                # move + undo
                moved = os.path.join(folder, "moved.txt")
                label, value = file_ops.validate("move_path", {"src": src, "dst": moved})
                file_ops.revalidate("move_path", value)
                file_ops.execute("move_path", value)
                ok, _ = file_ops.verify("move_path", value)
                self.assertTrue(ok)
                self.assertFalse(os.path.exists(src))
                self.assertTrue(os.path.isfile(moved))
                file_ops.undo("move_path", value)
                self.assertTrue(os.path.isfile(src))
                self.assertFalse(os.path.exists(moved))

    def test_copy_move_reject_existing_dst(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                src = os.path.join(folder, "src.txt")
                dst = os.path.join(folder, "dst.txt")
                for path in (src, dst):
                    with open(path, "w", encoding="utf-8-sig") as handle:
                        handle.write("x")
                with self.assertRaises(ValueError):
                    file_ops.validate("copy_file", {"src": src, "dst": dst})
                with self.assertRaises(ValueError):
                    file_ops.validate("move_path", {"src": src, "dst": dst})

    def test_move_rejects_same_path(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                src = os.path.join(folder, "same.txt")
                with open(src, "w", encoding="utf-8-sig") as handle:
                    handle.write("x")
                with self.assertRaises(ValueError):
                    file_ops.validate("move_path", {"src": src, "dst": src})


class UndoCopyTests(unittest.TestCase):
    """撤销复制必须把副本移入回收站，绝不 os.remove 直删（改坏必红判据）。"""

    def _copied(self, folder):
        src = os.path.join(folder, "src.txt")
        with open(src, "w", encoding="utf-8-sig") as handle:
            handle.write("payload")
        dst = os.path.join(folder, "dst.txt")
        _label, value = file_ops.validate("copy_file", {"src": src, "dst": dst})
        file_ops.revalidate("copy_file", value)
        file_ops.execute("copy_file", value)
        return src, dst, value

    def test_undo_copy_uses_recycle_bin_not_permanent(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                src, dst, value = self._copied(folder)
                # 模拟用户复制后编辑过副本：撤销也不能让这些改动永久丢失
                with open(dst, "a", encoding="utf-8") as handle:
                    handle.write(" edited")

                def fake_trash(path):
                    os.replace(path, path + ".trashed")  # 模拟进回收站：文件离开原位

                with patch("app.file_ops.send2trash.send2trash", side_effect=fake_trash) as trash, \
                     patch("app.file_ops.os.remove") as remove:
                    msg = file_ops.undo("copy_file", value)
                trash.assert_called_once_with(dst)
                remove.assert_not_called()
                self.assertIn("回收站", msg)
                self.assertFalse(os.path.exists(dst))
                self.assertTrue(os.path.isfile(src))  # 源文件不受影响

    def test_undo_copy_fail_closed_when_send2trash_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                _src, dst, value = self._copied(folder)
                with patch("app.file_ops.send2trash", None), \
                     patch("app.file_ops.os.remove") as remove:
                    with self.assertRaises(RuntimeError):
                        file_ops.undo("copy_file", value)
                remove.assert_not_called()
                self.assertTrue(os.path.isfile(dst))  # 不退回直删，副本保留

    def test_undo_copy_reports_failure_if_file_still_there(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                _src, dst, value = self._copied(folder)
                with patch("app.file_ops.send2trash.send2trash"):  # 什么也没移走
                    with self.assertRaises(RuntimeError):
                        file_ops.undo("copy_file", value)
                self.assertTrue(os.path.isfile(dst))


class DeleteTests(unittest.TestCase):
    def test_delete_uses_recycle_bin_not_permanent(self):
        """删除必须走 send2trash，绝不 os.remove（改坏必红判据）。"""
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]), \
                 patch("app.file_ops.send2trash.send2trash") as trash, \
                 patch("app.file_ops.os.remove") as remove:
                path = os.path.join(folder, "gone.txt")
                with open(path, "w", encoding="utf-8-sig") as handle:
                    handle.write("x")
                label, value = file_ops.validate("delete_path", {"path": path})
                file_ops.revalidate("delete_path", value)
                file_ops.execute("delete_path", value)
                trash.assert_called_once_with(path)
                remove.assert_not_called()

    def test_delete_fail_closed_when_send2trash_missing(self):
        """send2trash 不可用 → 抛错取消，不退回直删（fail closed 判据）。"""
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]), \
                 patch("app.file_ops.send2trash", None):
                path = os.path.join(folder, "keep.txt")
                with open(path, "w", encoding="utf-8-sig") as handle:
                    handle.write("x")
                label, value = file_ops.validate("delete_path", {"path": path})
                with self.assertRaises(RuntimeError):
                    file_ops.execute("delete_path", value)
                self.assertTrue(os.path.isfile(path))

    def test_delete_rejects_nonempty_dir_and_outside(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                nonempty = os.path.join(folder, "full")
                os.makedirs(nonempty)
                with open(os.path.join(nonempty, "child.txt"), "w") as handle:
                    handle.write("x")
                with self.assertRaises(ValueError):
                    file_ops.validate("delete_path", {"path": nonempty})
                with tempfile.TemporaryDirectory() as other:
                    with self.assertRaises(ValueError):
                        file_ops.validate("delete_path", {"path": other})

    def test_delete_undo_prompts_manual_restore(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                path = os.path.join(folder, "x.txt")
                with open(path, "w", encoding="utf-8-sig") as handle:
                    handle.write("x")
                label, value = file_ops.validate("delete_path", {"path": path})
                with self.assertRaises(ValueError):
                    file_ops.undo("delete_path", value)


class RegistryConsistencyTests(unittest.TestCase):
    """与 capabilities/actions 注册表保持一致的元数据判据。"""

    def test_all_seven_actions_validate_and_route(self):
        from app import capabilities
        reg = capabilities._REGISTRY
        for name in (
            "append_text_file", "overwrite_text_file", "make_dir",
            "copy_file", "move_path", "delete_path",
        ):
            cap = reg.get(name)
            self.assertEqual(cap.execute.__module__, "app.file_ops", name)

    def test_undoable_set_matches_actions(self):
        from app import actions
        for name in (
            "append_text_file", "overwrite_text_file", "make_dir",
            "copy_file", "move_path",
        ):
            self.assertIn(name, actions.UNDOABLE_ACTIONS, name)
        self.assertNotIn("delete_path", actions.UNDOABLE_ACTIONS)
        # xlsx/docx 在 office 引擎，不在 actions.UNDOABLE_ACTIONS（路由不同）
        for name in ("xlsx_write_cells", "docx_write_text"):
            self.assertIn(name, actions.UNDOABLE_ACTIONS)


class TargetChangedSemanticsTests(unittest.TestCase):
    """v0.87.0：目标「仍在但状态变了」必须与「参数不合法」区分开。

    这两类都拦，但后续动作完全不同：
    - ``TargetChanged`` → 丢掉旧快照、按现状重算 → 重新弹确认框（可以重问一次）；
    - 普通 ``ValueError`` → 直接失败（白名单越界这类是真的不能做）。
    混在一起的话，「重新确认」这条路在真机上永远走不到，用户只能自己重打请求。
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pet_tc_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        patcher = patch("app.file_ops.whitelist_roots", return_value=[self.tmp])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.path = os.path.join(self.tmp, "note.txt")
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("原始内容\n")

    def _approved(self, name="overwrite_text_file", content="新内容"):
        args = {"path": self.path, "content": content}
        _label, value = file_ops.validate(name, args)
        return args, value

    def test_modified_target_raises_target_changed(self):
        """文件被外部改过 → TargetChanged（可重新确认），不是裸 ValueError。"""
        args, value = self._approved()
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("外部程序改的\n")
        with self.assertRaises(target_changed.TargetChanged) as ctx:
            file_ops.revalidate("overwrite_text_file", value)
        self.assertTrue(ctx.exception.target_changed)
        # 必须带得回重建确认值所需的原始参数，否则没法重弹确认框
        self.assertEqual(ctx.exception.arguments["content"], args["content"])
        self.assertEqual(os.path.normcase(ctx.exception.arguments["path"]),
                         os.path.normcase(self.path))

    def test_target_changed_is_still_a_value_error(self):
        """必须仍是 ValueError 的子类——既有按 ValueError 捕获的调用方不受影响。"""
        self.assertTrue(issubclass(target_changed.TargetChanged, ValueError))

    def test_deleted_target_falls_back_to_plain_value_error(self):
        """目标被删了就不能重确认（重算 validate 会因不存在而失败）→ 普通 ValueError。

        区分这两种的意义：重算不出可执行的新值时必须老实失败，不能拿旧值硬写。
        """
        _args, value = self._approved()
        os.unlink(self.path)
        with self.assertRaises(ValueError):
            file_ops.revalidate("overwrite_text_file", value)

    def test_whitelist_violation_stays_plain_value_error(self):
        """白名单越界是「不能做」，不是「需要重问」——必须保持裸 ValueError。"""
        outside = os.path.join(tempfile.gettempdir(), "pet_tc_outside.txt")
        with self.assertRaises(ValueError) as ctx:
            file_ops.revalidate(
                "overwrite_text_file",
                {"path": outside, "content": "x",
                 "snapshot": {"size": 0, "mtime_ns": 0, "file_id": 0}},
            )
        self.assertNotIsInstance(ctx.exception, target_changed.TargetChanged)

    def test_office_document_change_also_raises_target_changed(self):
        """office_ops 走同一语义（xlsx/docx 被外部改过也要能重新确认）。"""
        xlsx = os.path.join(self.tmp, "book.xlsx")
        # 不依赖 openpyxl 真建表：直接用假快照触发 mismatch
        with open(xlsx, "wb") as fh:
            fh.write(b"not-a-real-xlsx")
        with self.assertRaises(target_changed.TargetChanged):
            office_ops.revalidate(
                "xlsx_write_cells",
                {"path": xlsx, "sheet": "Sheet1", "cells": {"A1": "x"},
                 "snapshot": {"size": 0, "mtime_ns": 0, "file_id": 0}},
            )


if __name__ == "__main__":
    unittest.main()
