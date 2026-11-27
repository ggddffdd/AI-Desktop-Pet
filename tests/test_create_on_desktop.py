"""v0.56.2：create_text_file 可直接写桌面（大哥 2026-11-28 拍板放开，改坏必红）。

原行为（默认写小伴输出）、不覆盖、内容未改才可撤销、撤销进回收站，一条都不放宽。
"""
import os
import tempfile
import unittest
from unittest.mock import patch

from app import actions, capabilities


class CreateOnDesktopTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.desktop = os.path.join(self._tmp.name, "Desktop")
        self.output = os.path.join(self._tmp.name, "小伴输出")
        os.makedirs(self.desktop)
        for target, folder in (("app.actions._desktop_folder", self.desktop),
                               ("app.actions._output_folder", self.output)):
            p = patch(target, return_value=folder)
            p.start()
            self.addCleanup(p.stop)

    def test_desktop_location_writes_to_desktop(self):
        label, value = actions.validate("create_text_file", {
            "filename": "今天代办.txt", "content": "把项目重新审核一遍", "location": "desktop"})
        self.assertIn("桌面", label)
        self.assertEqual(value["path"], os.path.join(self.desktop, "今天代办.txt"))
        actions.execute("create_text_file", value)
        ok, _note = actions.verify("create_text_file", value)
        self.assertTrue(ok)
        self.assertFalse(os.path.exists(self.output), "写桌面不应顺带建小伴输出")

    def test_default_is_still_output_folder(self):
        label, value = actions.validate("create_text_file", {"filename": "a.txt", "content": "x"})
        self.assertIn("小伴输出", label)
        self.assertEqual(value["location"], "output")
        self.assertEqual(value["path"], os.path.join(self.output, "a.txt"))

    def test_invalid_location_rejected(self):
        for bad in ("documents", "C:\\Windows", "../desktop", 1):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                actions.validate("create_text_file",
                                 {"filename": "a.txt", "content": "x", "location": bad})

    def test_never_overwrite_desktop_file(self):
        existing = os.path.join(self.desktop, "a.txt")
        with open(existing, "w", encoding="utf-8") as fh:
            fh.write("用户原有内容")
        with self.assertRaises(ValueError):
            actions.validate("create_text_file",
                             {"filename": "a.txt", "content": "x", "location": "desktop"})
        with open(existing, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "用户原有内容")

    def test_revalidate_keeps_location(self):
        _label, value = actions.validate("create_text_file", {
            "filename": "b.txt", "content": "x", "location": "desktop"})
        _label2, again = actions.revalidate("create_text_file", value)
        self.assertEqual(again["location"], "desktop")
        self.assertEqual(again["path"], value["path"])

    def test_undo_desktop_file_via_trash_only_if_unchanged(self):
        _label, value = actions.validate("create_text_file", {
            "filename": "c.txt", "content": "原文", "location": "desktop"})
        actions.execute("create_text_file", value)
        with patch("app.actions._trash_file") as trash, patch("app.actions.os.remove") as remove:
            actions.undo("create_text_file", value)
            trash.assert_called_once()
            remove.assert_not_called()
        with open(value["path"], "w", encoding="utf-8-sig", newline="") as fh:
            fh.write("用户改过")
        with self.assertRaises(ValueError):
            actions.undo("create_text_file", value)

    def test_undo_rejects_outside_both_folders(self):
        outside = os.path.join(self._tmp.name, "elsewhere.txt")
        with open(outside, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write("x")
        with self.assertRaises(ValueError):
            actions.undo("create_text_file", {"path": outside, "content": "x"})

    def test_schema_location_optional_enum(self):
        spec = next(t for t in capabilities.tool_specs()
                    if t["function"]["name"] == "create_text_file")["function"]["parameters"]
        self.assertEqual(spec["properties"]["location"]["enum"], ["output", "desktop"])
        self.assertNotIn("location", spec["required"])
        self.assertFalse(spec["additionalProperties"])

    def test_desktop_has_separate_trust_scope(self):
        self.assertEqual(capabilities.scope_label("create_text_file", {"location": "desktop"}),
                         "file:write:桌面")
        self.assertEqual(capabilities.scope_label("create_text_file", {"path": "x"}),
                         "file:write:小伴输出")


if __name__ == "__main__":
    unittest.main()
