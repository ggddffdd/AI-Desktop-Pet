"""真实配置文件安全判据 —— 防止「只改代码默认值、没改生效配置」的假修复。

背景：2026-11-23 审计文档声称已把 allow_browser 置为 false，
但实测 policy_from_config(cfg.load()).allow_browser = True：
config.json / config.example.json / config.py DEFAULTS 三处仍是 true。
当时 325 个单测全部只喂空字典，没一个读真实配置，所以全绿也漏检。

本文件专测「真实生效路径」+「源码缺省值漂移」，任何一处回退都会红。
"""

import json
import os
import re
import unittest
from unittest.mock import patch

from app import ai_client, config as cfg, permission_audit
from app.capabilities import policy_from_config

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class RealConfigBrowserGuardTests(unittest.TestCase):
    def test_runtime_config_has_browser_off(self):
        self.assertIn("permissions", cfg.load())
        self.assertFalse(cfg.load()["permissions"]["allow_browser"])

    def test_template_config_has_browser_off(self):
        with open(os.path.join(ROOT, "config.example.json"), encoding="utf-8") as f:
            template = json.load(f)
        self.assertFalse(template["permissions"]["allow_browser"])

    def test_code_default_has_browser_off(self):
        self.assertFalse(cfg.DEFAULTS["permissions"]["allow_browser"])

    def test_policy_from_real_and_empty_config_off(self):
        self.assertFalse(policy_from_config(cfg.load()).allow_browser)
        self.assertFalse(policy_from_config({}).allow_browser)

    def test_permission_audit_snapshot_default_off(self):
        self.assertFalse(permission_audit.snapshot({})["allow_browser"])

    def test_browser_read_denied_when_permission_missing(self):
        with patch("app.config.load", return_value={"permissions": {}}):
            with self.assertRaises(ValueError):
                ai_client.run_readonly_tool("browser_read", {})

    def test_no_source_file_enables_browser_by_default(self):
        """漂移守卫：源码/配置模板中不得出现 allow_browser 的 true 缺省值。"""
        offenders = []
        skip_dirs = {"__pycache__", "tests", "dist", "build", ".backup-20261123-003653"}
        for base, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in skip_dirs]
            for name in files:
                if not (name.endswith(".py") or name.endswith(".json")):
                    continue
                if ".bak" in name or "-2026" in name:
                    continue
                path = os.path.join(base, name)
                try:
                    with open(path, encoding="utf-8") as f:
                        text = f.read()
                except (UnicodeDecodeError, OSError):
                    continue
                for m in re.finditer(
                    r'''allow_browser["']?\s*(?:[:=]|,\s*)\s*(True|true)\b''', text
                ):
                    line = text.count("\n", 0, m.start()) + 1
                    offenders.append(f"{os.path.relpath(path, ROOT)}:{line}")
        self.assertEqual(
            offenders, [],
            "以下位置仍把 allow_browser 设为 true: " + ", ".join(offenders),
        )


if __name__ == "__main__":
    unittest.main()
