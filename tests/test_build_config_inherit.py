"""v0.44.0 打包配置继承（自检报告第 1 节：我造成的配置覆盖）。

背景：源码 config.json 只是出厂模板；用户在运行中改的设置只存在旧包目录里。
从 v0.41 起三次打包用模板覆盖新包，冲掉了用户设置。

判据（改坏必红）：
1. 有上一版包内配置 → 新包逐字节继承它（不是源码模板）。
2. 没有上一版（首次打包）→ 才用源码模板。
3. 任一来源含明文 api_key → 拒绝，什么都不写。
4. 上一版配置损坏 → 拒绝，不悄悄退回模板（那等于静默清空用户设置）。
5. build.ps1 必须调用本工具，且不再直接把源码 config 复制进新包。
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import inherit_config  # noqa: E402

USER_CONFIG = {
    "ai": {"provider": "deepseek", "model": "deepseek-flash", "api_key": ""},
    "pet": {"skin": "trump-video", "size": 160},
    "hotkey": "ctrl+alt+b",
}
TEMPLATE_CONFIG = {
    "ai": {"provider": "agnes", "model": "agnes-3.0-flash", "api_key": ""},
    "pet": {"skin": "boss", "size": 136},
    "hotkey": "ctrl+alt+b",
}


class InheritConfigTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def _path(self, name, data=None):
        path = os.path.join(self.tmp, name)
        if data is not None:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as target:
                target.write(data if isinstance(data, bytes) else json.dumps(data).encode("utf-8"))
        return path

    def test_previous_config_is_inherited_byte_for_byte(self):
        # 带缩进/换行的用户配置：必须原样复制，不能被重新序列化
        user_bytes = json.dumps(USER_CONFIG, ensure_ascii=False, indent=4).encode("utf-8") + b"\r\n"
        previous = self._path("old/config.json", user_bytes)
        template = self._path("config.json", TEMPLATE_CONFIG)
        out = self._path("new/config.json")
        report = inherit_config.inherit_config(previous, template, out)
        self.assertEqual(report["source_kind"], "previous")
        with open(out, "rb") as written:
            self.assertEqual(written.read(), user_bytes, "新包配置必须与上一版逐字节一致")
        # 报告只列键名差异，帮助核对「哪些是用户自己的设置」
        self.assertIn("ai", report["changed_keys_vs_template"])
        self.assertIn("pet", report["changed_keys_vs_template"])

    def test_template_used_only_when_no_previous(self):
        template = self._path("config.json", TEMPLATE_CONFIG)
        out = self._path("new/config.json")
        report = inherit_config.inherit_config(None, template, out)
        self.assertEqual(report["source_kind"], "template")
        with open(out, encoding="utf-8") as written:
            self.assertEqual(json.load(written), TEMPLATE_CONFIG)

    def test_missing_previous_path_falls_back_to_template(self):
        template = self._path("config.json", TEMPLATE_CONFIG)
        out = self._path("new/config.json")
        report = inherit_config.inherit_config(os.path.join(self.tmp, "nope.json"), template, out)
        self.assertEqual(report["source_kind"], "template")

    def test_no_sources_at_all_writes_nothing(self):
        out = self._path("new/config.json")
        report = inherit_config.inherit_config(None, None, out)
        self.assertEqual(report["source_kind"], "none")
        self.assertFalse(os.path.exists(out))

    def test_plaintext_key_in_previous_is_rejected(self):
        previous = self._path("old/config.json", {**USER_CONFIG, "api_key": "sk-leak"})
        template = self._path("config.json", TEMPLATE_CONFIG)
        out = self._path("new/config.json")
        with self.assertRaises(inherit_config.ConfigRejected):
            inherit_config.inherit_config(previous, template, out)
        self.assertFalse(os.path.exists(out), "被拒绝时不能留下任何配置文件")

    def test_plaintext_key_nested_in_section_is_rejected(self):
        # 真实结构里 api_key 在 ai 节下：文本护栏必须对任意层级的 api_key 生效
        previous = self._path("old/config.json", {
            **USER_CONFIG, "ai": {**USER_CONFIG["ai"], "api_key": "sk-leak"}})
        template = self._path("config.json", TEMPLATE_CONFIG)
        out = self._path("new/config.json")
        with self.assertRaises(inherit_config.ConfigRejected):
            inherit_config.inherit_config(previous, template, out)
        self.assertFalse(os.path.exists(out))

    def test_plaintext_key_in_template_is_rejected(self):
        template = self._path("config.json", {**TEMPLATE_CONFIG, "api_key": "sk-leak"})
        out = self._path("new/config.json")
        with self.assertRaises(inherit_config.ConfigRejected):
            inherit_config.inherit_config(None, template, out)
        self.assertFalse(os.path.exists(out))

    def test_corrupt_previous_is_rejected_not_replaced_by_template(self):
        previous = self._path("old/config.json", b"{ this is not json")
        template = self._path("config.json", TEMPLATE_CONFIG)
        out = self._path("new/config.json")
        with self.assertRaises(inherit_config.ConfigRejected):
            inherit_config.inherit_config(previous, template, out)
        self.assertFalse(os.path.exists(out), "损坏的旧配置不能被模板悄悄顶替")

    def test_cli_reports_source_and_exit_code(self):
        previous = self._path("old/config.json", USER_CONFIG)
        template = self._path("config.json", TEMPLATE_CONFIG)
        out = self._path("new/config.json")
        proc = subprocess.run(
            [sys.executable, os.path.join(ROOT, "tools", "inherit_config.py"),
             "--previous", previous, "--template", template, "--out", out],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("已继承上一版包内配置", proc.stdout)
        with open(out, encoding="utf-8") as written:
            self.assertEqual(json.load(written), USER_CONFIG)


class BuildScriptWiringTests(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(ROOT, "build.ps1"), encoding="utf-8-sig") as source:
            self.script = source.read()

    def test_build_calls_inherit_tool(self):
        self.assertIn("tools\\inherit_config.py", self.script, "build.ps1 未调用配置继承工具")
        self.assertIn('"--previous", $previousConfig', self.script,
                      "build.ps1 没把上一版包内配置交给继承工具")
        self.assertIn("inherit_config.py", self.script)
        inherit_call = self.script.index("& $Python @inheritArgs")
        following = self.script[inherit_call:inherit_call + 300]
        self.assertIn("if ($LASTEXITCODE -ne 0) {", following, "继承工具失败时必须中止打包")
        self.assertIn("throw", following, "继承工具失败时必须中止打包")

    def test_build_no_longer_copies_source_template_directly(self):
        self.assertNotIn("Copy-Item -LiteralPath $srcConfig -Destination $config",
                         self.script, "禁止再把源码模板直接复制进新包（会冲掉用户设置）")

    def test_previous_config_captured_before_archive(self):
        capture = self.script.index("$previousConfig = Join-Path $archived")
        rename = self.script.index("Rename-Item -LiteralPath $dist")
        self.assertGreater(capture, rename, "必须在旧目录归档之后再去取它的 config.json")


if __name__ == "__main__":
    unittest.main()
