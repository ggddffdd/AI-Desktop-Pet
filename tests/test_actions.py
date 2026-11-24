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
        with self.assertRaises(ValueError):
            actions.validate("open_app", {"app": "powershell"})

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
