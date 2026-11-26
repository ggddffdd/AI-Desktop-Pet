"""v0.40.0 文件进剪贴板（CF_HDROP）：发图片/文件到微信的正确姿势。"""
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import capabilities, system_actions


class ValidateClipboardFilesTests(unittest.TestCase):
    def test_rejects_empty_and_too_many(self):
        with self.assertRaises(ValueError):
            system_actions._validate_clipboard_files([])
        # 用 21 个合法路径，确保命中数量上限而不是提前被路径校验拦下。
        with tempfile.TemporaryDirectory() as d:
            paths = []
            for i in range(21):
                p = os.path.join(d, f"f{i}.png")
                with open(p, "wb") as fh:
                    fh.write(b"x")
                paths.append(p)
            with patch("app.file_ops.whitelist_roots", return_value=[d]):
                with self.assertRaises(ValueError):
                    system_actions._validate_clipboard_files(paths)

    def test_rejects_non_string(self):
        with self.assertRaises(ValueError):
            system_actions._validate_clipboard_files([123])

    def test_accepts_existing_file_under_downloads(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.png")
            with open(p, "wb") as fh:
                fh.write(b"png")
            with patch("app.file_ops.whitelist_roots", return_value=[d]):
                clean = system_actions._validate_clipboard_files([p])
            self.assertEqual(clean, [os.path.abspath(p)])

    def test_rejects_missing_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "missing.png")
            with patch("app.file_ops.whitelist_roots", return_value=[d]):
                with self.assertRaises(ValueError):
                    system_actions._validate_clipboard_files([p])

    def test_rejects_path_outside_whitelist(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.png")
            with open(p, "wb") as fh:
                fh.write(b"x")
            with patch("app.file_ops.whitelist_roots", return_value=[os.path.join(d, "sub")]):
                with self.assertRaises(ValueError):
                    system_actions._validate_clipboard_files([p])

    def test_dedupes_paths(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.png")
            with open(p, "wb") as fh:
                fh.write(b"x")
            with patch("app.file_ops.whitelist_roots", return_value=[d]):
                clean = system_actions._validate_clipboard_files([p, p])
            self.assertEqual(len(clean), 1)


class ClipboardFilesCapabilityTests(unittest.TestCase):
    def test_registered_high_risk_and_scope(self):
        self.assertIn("clipboard_write_files", capabilities.action_names())
        self.assertTrue(capabilities.is_high_risk("clipboard_write_files"))
        self.assertEqual(
            capabilities.scope_label("clipboard_write_files", {"paths": ["x"]}),
            "clipboard:files",
        )

    def test_validate_returns_label_and_clean_paths(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.png")
            with open(p, "wb") as fh:
                fh.write(b"x")
            with patch("app.file_ops.whitelist_roots", return_value=[d]):
                label, value = system_actions.validate("clipboard_write_files", {"paths": [p]})
            self.assertIn("1 个文件", label)
            self.assertEqual(value, {"paths": [os.path.abspath(p)]})

    def test_permission_gate_denies_when_clipboard_off(self):
        policy = capabilities.policy_from_config({"permissions": {"allow_clipboard": False}})
        with self.assertRaises(capabilities.PermissionDenied):
            capabilities.validate("clipboard_write_files", {"paths": ["x"]}, policy=policy)

    def test_rejects_extra_arguments_at_dispatch(self):
        # 参数用 _tool schema 的 required/additionalProperties 收敛。
        specs = {s["function"]["name"]: s for s in capabilities.brain_tool_specs()}
        schema = specs["clipboard_write_files"]["function"]["parameters"]
        self.assertEqual(schema["required"], ["paths"])
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["properties"]["paths"]["maxItems"], 20)


if __name__ == "__main__":
    unittest.main()
