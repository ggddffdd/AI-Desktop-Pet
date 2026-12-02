import os
import tempfile
import unittest
from unittest.mock import patch

from app import actions


class ActionValidationTests(unittest.TestCase):
    def test_open_website_accepts_https(self):
        label, value = actions.validate("open_website", {"url": "https://example.com/a?b=1"})
        self.assertIn("https://example.com", label)
        self.assertEqual(value, "https://example.com/a?b=1")

    def test_open_website_rejects_non_http_scheme(self):
        with self.assertRaises(ValueError):
            actions.validate("open_website", {"url": "file:///C:/Windows/win.ini"})

    def test_open_website_rejects_embedded_credentials(self):
        with self.assertRaises(ValueError):
            actions.validate("open_website", {"url": "https://user:pass@example.com/"})

    def test_open_app_rejects_unknown_app(self):
        # v0.22.0：本机发现层查无此应用时仍如实拒绝（确定性：打桩发现层）。
        with patch("app.app_discovery.find_app", return_value=None):
            with self.assertRaises(ValueError):
                actions.validate("open_app", {"app": "not_installed_app_xyz"})

    def test_open_app_rejects_path_like_name(self):
        # 只按应用名称发现，不接受路径、特殊字符、控制字符、超长串。
        for bad in (
            "C:/Windows/System32/cmd.exe", r"C:\evil\run.exe", "..",
            "微信\nextra", "a" * 65, "", None, "  ",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    actions.validate("open_app", {"app": bad})

    def test_open_app_rejects_path_like_name_even_if_discoverable(self):
        """非法名字即使恰好能被发现层找到，也必须先被名称格式挡掉。

        为什么单独补这条：`test_open_app_rejects_path_like_name` 用的那些非法样本
        （带路径、带控制字符、超长串）**在发现层本来就查不到**，所以把格式校验
        整段删掉它照样抛 ValueError——变异改坏后测试仍绿，判据等于没生效。
        这里把发现层打桩成"什么都能找到"，格式校验才成为唯一的拦截点。
        """
        with patch("app.app_discovery.find_app",
                   return_value=("evil", r"C:\evil\run.exe")):
            for bad in ("C:/Windows/System32/cmd.exe", r"C:\evil\run.exe",
                        "微信\nextra", "a" * 65):
                with self.subTest(bad=bad):
                    with self.assertRaises(ValueError):
                        actions.validate("open_app", {"app": bad})
        actions._DISCOVERED_APPS.clear()

    def test_open_app_resolves_discovered_app(self):
        # 点名「微信」：发现层命中即放行，value 为小写名字供 execute 复用。
        self.addCleanup(actions._DISCOVERED_APPS.pop, "微信", None)
        with patch(
            "app.app_discovery.find_app",
            return_value=("微信", r"C:\Program Files\Tencent\WeChat\WeChat.exe"),
        ):
            label, value = actions.validate("open_app", {"app": "微信"})
        self.assertEqual(label, "打开应用：微信")
        self.assertEqual(value, "微信")
        # validate 缓存了发现结果，execute 不再重新发现。
        self.assertIn("微信", actions._DISCOVERED_APPS)

    def test_open_app_execute_discovered_exe(self):
        actions._DISCOVERED_APPS["微信"] = (
            "微信", r"C:\Program Files\Tencent\WeChat\WeChat.exe",
        )
        try:
            # v0.36.0：护栏会检测已运行窗口，这里显式设为「没找到」以锁住启动分支。
            with patch("app.actions.find_running_app_window", return_value=None), \
                 patch("app.actions.subprocess.Popen") as popen:
                self.assertEqual(actions.execute("open_app", "微信"), "已启动微信。")
            popen.assert_called_once_with(
                [r"C:\Program Files\Tencent\WeChat\WeChat.exe"], close_fds=True
            )
        finally:
            actions._DISCOVERED_APPS.pop("微信", None)

    def test_open_app_execute_discovered_lnk_uses_startfile(self):
        actions._DISCOVERED_APPS["某软件"] = ("某软件", r"C:\Users\x\Desktop\某软件.lnk")
        try:
            with patch("app.actions.find_running_app_window", return_value=None), \
                 patch("app.actions.os.startfile") as startfile:
                self.assertEqual(actions.execute("open_app", "某软件"), "已启动某软件。")
            startfile.assert_called_once_with(r"C:\Users\x\Desktop\某软件.lnk")
        finally:
            actions._DISCOVERED_APPS.pop("某软件", None)

    def test_open_app_execute_unknown_refuses(self):
        with patch("app.app_discovery.find_app", return_value=None):
            with self.assertRaises(ValueError):
                actions.execute("open_app", "ghost_app_xyz")

    def test_open_app_builtin_path_unchanged(self):
        label, value = actions.validate("open_app", {"app": "notepad"})
        self.assertEqual(label, "打开应用：记事本")
        self.assertEqual(value, "notepad")

    def test_open_app_builtin_chinese_alias(self):
        # 用户喊中文「计算器」「画图」直连内置四件套，不绕发现层。
        for name, key in (("计算器", "calculator"), ("画图", "paint"),
                          ("记事本", "notepad"), ("文件资源管理器", "explorer")):
            with self.subTest(name=name):
                label, value = actions.validate("open_app", {"app": name})
                self.assertEqual(value, key)
                self.assertIn(name, label)

    def test_adjust_volume_rejects_unknown_direction(self):
        with self.assertRaises(ValueError):
            actions.validate("adjust_volume", {"direction": "max"})

    def test_create_text_file_rejects_path_traversal(self):
        with self.assertRaises(ValueError):
            actions.validate("create_text_file", {"filename": "../escape.txt", "content": "x"})

    def test_create_text_file_rejects_unsupported_extension(self):
        with self.assertRaises(ValueError):
            actions.validate("create_text_file", {"filename": "run.exe", "content": "x"})

    def test_create_text_file_rejects_reserved_name(self):
        with self.assertRaises(ValueError):
            actions.validate("create_text_file", {"filename": "CON.txt", "content": "x"})

    def test_type_text_rejects_control_characters(self):
        with self.assertRaises(ValueError):
            actions.validate("type_text", {"app": "notepad", "text": "hello\x00world"})

    def test_clean_temp_files_rejects_arguments(self):
        with self.assertRaises(ValueError):
            actions.validate("clean_temp_files", {"path": "C:/Windows"})

    def test_clean_temp_files_keeps_confirmed_manifest_when_temp_changed(self):
        root = os.path.join(tempfile.gettempdir(), "confirmed-temp-root")
        manifest = {
            "root": root,
            "files": [{"path": os.path.join(root, "old.tmp"), "size": 1024}],
        }
        current = {
            "root": root,
            "files": [{"path": os.path.join(root, "newer.tmp"), "size": 1}],
        }
        with patch("app.environment.confirmed_temp_cleanup_manifest", return_value=current):
            label, value = actions.revalidate("clean_temp_files", manifest)
        self.assertEqual(value, manifest)
        self.assertIn("1 个文件", label)

    def test_clean_temp_files_rejects_manifest_from_another_root(self):
        with patch(
            "app.environment.confirmed_temp_cleanup_manifest",
            return_value={
                "root": os.path.join(tempfile.gettempdir(), "current"),
                "files": [{"path": os.path.join(tempfile.gettempdir(), "current", "a.tmp"), "size": 1}],
            },
        ):
            with self.assertRaises(ValueError):
                actions.revalidate(
                    "clean_temp_files",
                    {"root": os.path.join(tempfile.gettempdir(), "other"), "files": []},
                )

    def test_open_file_accepts_allowlisted_file_under_user_root(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "方案.pptx")
            open(path, "wb").close()
            with patch("app.file_index.default_roots", return_value=[folder]):
                label, value = actions.validate("open_file", {"path": path})
                self.assertIn(path, label)
                self.assertEqual(value, {"path": path})
                with patch("app.actions.os.startfile") as startfile:
                    result = actions.execute("open_file", value)
                startfile.assert_called_once_with(path)
                self.assertIn("默认应用", result)
            self.assertTrue(actions.is_high_risk("open_file"))

    def test_open_file_rejects_executable_and_outside_root(self):
        with tempfile.TemporaryDirectory() as folder:
            exe = os.path.join(folder, "run.exe")
            open(exe, "wb").close()
            with patch("app.file_index.default_roots", return_value=[folder]):
                with self.assertRaises(ValueError):
                    actions.validate("open_file", {"path": exe})

            with tempfile.TemporaryDirectory() as other:
                outside = os.path.join(other, "outside.txt")
                open(outside, "wb").close()
                with patch("app.file_index.default_roots", return_value=[folder]):
                    with self.assertRaises(ValueError):
                        actions.validate("open_file", {"path": outside})

    def test_open_file_revalidation_uses_original_path(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "notes.txt")
            open(path, "wb").close()
            with patch("app.file_index.default_roots", return_value=[folder]):
                label, value = actions.revalidate("open_file", {"path": path})
                self.assertIn(path, label)
                self.assertEqual(value, {"path": path})

    def test_verify_created_file_checks_content(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "note.txt")
            content = "产品介绍\n第二行"
            with open(path, "w", encoding="utf-8-sig", newline="") as output:
                output.write(content)
            verified, note = actions.verify(
                "create_text_file", {"path": path, "content": content}
            )
            self.assertTrue(verified)
            self.assertIn("内容", note)

            with open(path, "w", encoding="utf-8-sig", newline="") as output:
                output.write("被改过的内容")
            verified, note = actions.verify(
                "create_text_file", {"path": path, "content": content}
            )
            self.assertFalse(verified)
            self.assertIn("不一致", note)

    def test_undo_created_file_only_when_content_unchanged(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "created.txt")
            content = "小伴创建的内容"
            with open(path, "w", encoding="utf-8-sig", newline="") as output:
                output.write(content)
            with patch("app.actions._output_folder", return_value=folder), \
                 patch("send2trash.send2trash", side_effect=os.remove) as trash:
                message = actions.undo(
                    "create_text_file", {"path": path, "content": content}
                )
                trash.assert_called_once_with(path)
                self.assertFalse(os.path.exists(path))
                self.assertIn("已撤销", message)
                self.assertIn("回收站", message)

            with open(path, "w", encoding="utf-8-sig", newline="") as output:
                output.write("用户在创建后改了内容")
            with patch("app.actions._output_folder", return_value=folder):
                with self.assertRaises(ValueError):
                    actions.undo(
                        "create_text_file", {"path": path, "content": content}
                    )
            self.assertTrue(os.path.exists(path))

    def test_undo_rejects_path_outside_output_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            outside = os.path.join(folder, "outside.txt")
            with open(outside, "w", encoding="utf-8-sig", newline="") as output:
                output.write("x")
            with patch("app.actions._output_folder", return_value=os.path.join(folder, "output")):
                with self.assertRaises(ValueError):
                    actions.undo(
                        "create_text_file", {"path": outside, "content": "x"}
                    )

    def test_clean_temp_files_deletes_unchanged_manifest_file(self):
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
            with patch("send2trash.send2trash", side_effect=os.remove) as trash:
                result = actions.execute("clean_temp_files", manifest)
                trash.assert_called_once_with(path)
            self.assertFalse(os.path.exists(path))
            self.assertIn("移入回收站", result)

    def test_verify_cleanup_checks_manifest_files_are_gone(self):
        with tempfile.TemporaryDirectory() as folder:
            first = os.path.join(folder, "a.tmp")
            second = os.path.join(folder, "b.tmp")
            open(first, "wb").close()
            open(second, "wb").close()
            manifest = {"files": [{"path": first}, {"path": second}]}

            verified, note = actions.verify("clean_temp_files", manifest)
            self.assertFalse(verified)
            self.assertIn("2", note)

            os.remove(first)
            os.remove(second)
            verified, note = actions.verify("clean_temp_files", manifest)
            self.assertTrue(verified)
            self.assertIn("不存在", note)


if __name__ == "__main__":
    unittest.main()
