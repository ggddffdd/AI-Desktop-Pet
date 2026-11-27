"""v0.53.0 安全配套判据：B9 危险程序黑名单 + B10 确认框显示写入内容。

B9：按名字发现应用时拒绝 cmd/PowerShell/终端/解释器，解析结果二次复核；
    打开网页/软件/设置进高风险清单（auto 档不豁免）。
B10：文件/表格/文档/派单写入的确认文案必须展示实际内容，长文本截断、
    token 脱敏；validate 与 revalidate 两条路径都走同一处。
"""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import actions, app_discovery, capabilities, confirm_detail


class DangerousAppTests(unittest.TestCase):
    def test_shell_and_interpreter_names_are_blocked(self):
        blocked = (
            "cmd", "cmd.exe", "PowerShell", "Windows PowerShell", "powershell 7",
            "PowerShell Pro 2026", "Python IDE",  # 精确名单外，靠长 token 命中
            "pwsh", "wsl", "bash", "Git Bash", "python", "python3", "node",
            "npm", "npx", "Anaconda Prompt", "命令提示符", "终端", "运行",
            "regedit", "wscript", "cscript", "mshta", "rundll32", "shutdown",
            "diskpart", "certutil", "bitsadmin", "schtasks",
        )
        for name in blocked:
            with self.subTest(name=name):
                self.assertTrue(app_discovery.is_dangerous_app(name), name)

    def test_normal_apps_are_not_blocked(self):
        safe = (
            "微信", "WeChat", "微信开发者工具", "Chrome", "记事本",
            "文件资源管理器", "网易云音乐", "小伴桌宠",
        )
        for name in safe:
            with self.subTest(name=name):
                self.assertFalse(app_discovery.is_dangerous_app(name), name)

    def test_script_suffix_does_not_block_normal_tool_name(self):
        # dsh.cmd 的「.cmd」只是扩展名，不能把普通工具误判成 shell。
        self.assertFalse(app_discovery.is_dangerous_app("dsh", r"C:\Tools\dsh.cmd"))

    def test_find_app_refuses_before_searching_system_paths(self):
        with patch.object(app_discovery, "_search") as search:
            with self.assertRaises(app_discovery.DangerousAppError) as caught:
                app_discovery.find_app("cmd")
        self.assertIn("安全", str(caught.exception))
        search.assert_not_called()  # 不能先搜再拦

    def test_safe_looking_launcher_pointing_to_shell_is_refused(self):
        hit = ("我的工具", r"C:\Windows\System32\cmd.exe")
        with self.assertRaises(app_discovery.DangerousAppError):
            app_discovery.require_safe_launcher("我的工具", hit)
        self.assertEqual(
            app_discovery.require_safe_launcher("微信", ("微信", r"D:\Apps\WeChat.exe")),
            ("微信", r"D:\Apps\WeChat.exe"),
        )

    def test_open_app_validate_blocks_shell_but_keeps_builtin_apps(self):
        with self.assertRaises(ValueError) as caught:
            actions.validate("open_app", {"app": "PowerShell"})
        self.assertIn("安全", str(caught.exception))
        label, value = actions.validate("open_app", {"app": "notepad"})
        self.assertIn("记事本", label)
        self.assertEqual(value, "notepad")

    def test_cached_launcher_is_rechecked_before_execution(self):
        key = "v053-recheck-probe"
        bad = ("工具", r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe")
        with patch.dict(actions._DISCOVERED_APPS, {key: bad}):
            with self.assertRaises(app_discovery.DangerousAppError):
                actions._resolve_open_app(key)

    def test_three_open_actions_are_high_risk(self):
        high = set(capabilities.high_risk_names())
        for name in ("open_app", "open_website", "open_settings"):
            with self.subTest(name=name):
                self.assertIn(name, high)
                self.assertTrue(capabilities.is_high_risk(name))
        self.assertFalse(capabilities.is_high_risk("focus_app"))

    def test_tool_description_warns_model_not_to_launch_shell(self):
        spec = capabilities._ACTION_TOOLS_BY_NAME["open_app"]["function"]["description"]
        self.assertIn("cmd", spec)
        self.assertIn("PowerShell", spec)


class ConfirmDetailTests(unittest.TestCase):
    def test_compact_folds_lines_truncates_and_masks_tokens(self):
        text = "第一行\n第二行 sk-abcdefghijklmnopqrstuvwxyz " + "长" * 500
        preview = confirm_detail.compact(text)
        self.assertIn("第一行", preview)
        self.assertIn("↵", preview)
        self.assertIn("已截断", preview)
        self.assertIn("已脱敏", preview)
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz", preview)

    def test_all_write_actions_are_mapped(self):
        writes = {
            "append_text_file", "overwrite_text_file", "create_text_file",
            "xlsx_write_cells", "docx_write_text", "delegate_cli", "delegate_gui",
        }
        for name in writes:
            with self.subTest(name=name):
                covered = (
                    name in confirm_detail._TEXT_FIELD_ACTIONS
                    or name == "xlsx_write_cells"
                    or name in confirm_detail._DELEGATE_ACTIONS
                )
                self.assertTrue(covered, name)

    def _label_via_registry(self, name, label, value, method="validate"):
        # Capability 是 frozen dataclass，替换注册表取到的假对象而不是改字段。
        fake = SimpleNamespace(
            validate=lambda *_args, **_kwargs: (label, value),
            revalidate=lambda *_args, **_kwargs: (label, value),
        )
        with patch.object(capabilities._REGISTRY, "get", return_value=fake):
            if method == "validate":
                return capabilities.validate(name, {})[0]
            return capabilities.revalidate(name, value)[0]

    def test_text_file_preview_reaches_confirmation_label(self):
        label = self._label_via_registry(
            "append_text_file", "向文件末尾追加内容：D:\\笔记.md",
            {"path": r"D:\笔记.md", "content": "这是真要追加的字"},
        )
        self.assertIn("写入内容：这是真要追加的字", label)

    def test_overwrite_preview_also_on_revalidate(self):
        value = {"path": r"D:\日志.txt", "content": "覆盖后的内容"}
        label = self._label_via_registry(
            "overwrite_text_file", "覆盖文件：D:\\日志.txt", value, method="revalidate",
        )
        self.assertIn("覆盖后的内容", label)

    def test_xlsx_preview_shows_cells_and_values(self):
        label = self._label_via_registry(
            "xlsx_write_cells", "向表格写入 2 个单元格",
            {"path": r"D:\账目.xlsx", "cells": {"A1": "合计", "B2": 42}},
        )
        self.assertIn("A1=合计", label)
        self.assertIn("B2=42", label)

    def test_docx_preview_shows_paragraph_text(self):
        label = self._label_via_registry(
            "docx_write_text", "向文档追加 2 个段落",
            {"path": r"D:\合同.docx", "text": "第一段\n\n第二段"},
        )
        self.assertIn("第一段", label)
        self.assertIn("第二段", label)

    def test_delegate_preview_shows_actual_task(self):
        label = self._label_via_registry(
            "delegate_cli", "派单给 dsh 执行任务",
            {"agent_id": "dsh", "task": "刷新 DNS 并复查结果"},
        )
        self.assertIn("任务内容：刷新 DNS 并复查结果", label)

    def test_non_write_actions_keep_their_label(self):
        label = confirm_detail.augment_label("open_app", "打开应用：微信", {"app": "微信"})
        self.assertEqual(label, "打开应用：微信")


if __name__ == "__main__":
    unittest.main()
