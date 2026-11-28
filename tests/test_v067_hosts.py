"""v0.67.0 阶段2第十包：hosts 文件管理（只读查看 + 受控编辑）双向判据。

只读 view_hosts（environment.py，指纹 + 精简映射）；提权 edit_hosts（elevation
FILE_WRITE_JOBS 路径写死 + 内容校验 + 提权进程备份/原子写 + maintenance 指纹绑定 +
可撤销）。写系统文件是风险最高的一项，判据重点守住「防盲写/防注入/可恢复」。
"""
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import capabilities, elevation, environment, maintenance  # noqa: E402
from app.brain import prompts  # noqa: E402

GOOD_HOSTS = (
    "# comment\n"
    "127.0.0.1 localhost\n"
    "192.168.43.7 host.docker.internal\n"
    "192.168.43.7 gateway.docker.internal\n"
)


class HostsParseTests(unittest.TestCase):
    """只读解析：注释/空行忽略、IP+主机名映射、失败降级、指纹稳定。"""

    def test_parse_hosts_text(self):
        entries = environment._parse_hosts_text(GOOD_HOSTS)
        self.assertEqual(len(entries), 3)
        self.assertEqual(entries[0], {"ip": "127.0.0.1", "hosts": ["localhost"]})
        self.assertEqual(entries[1]["hosts"], ["host.docker.internal"])

    def test_parse_hosts_ignores_malformed(self):
        text = "# c\nnot-an-ip foo\n999.999.999.999 bad\n127.0.0.1 ok\n"
        entries = environment._parse_hosts_text(text)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["ip"], "127.0.0.1")

    def test_parse_hosts_none_on_non_string(self):
        self.assertIsNone(environment._parse_hosts_text(None))
        self.assertIsNone(environment._parse_hosts_text(123))

    def test_hosts_report_reads_temp_file(self):
        with tempfile.NamedTemporaryFile("w", encoding="utf-8-sig", delete=False, suffix="-hosts") as f:
            f.write(GOOD_HOSTS)
            path = f.name
        try:
            report = environment.hosts_report(path=path)
            self.assertTrue(report["available"])
            self.assertEqual(len(report["entries"]), 3)
            self.assertIsNotNone(report["fingerprint"])
            self.assertEqual(len(report["fingerprint"]), 64)
        finally:
            os.unlink(path)

    def test_hosts_report_missing_file_degrades(self):
        report = environment.hosts_report(path=r"C:\no\such\hosts\file")
        self.assertFalse(report["available"])
        self.assertIsNone(report["content"])
        self.assertIn("reason", report)

    def test_hosts_dispatcher_rejects_args(self):
        from app import ai_client
        with self.assertRaises(ValueError):
            ai_client.run_readonly_tool("view_hosts", {"path": "x"})


class HostsContentValidationTests(unittest.TestCase):
    """内容校验：合法 hosts 行放行，注入/非法字符/超长一律拒绝。"""

    def test_valid_content(self):
        self.assertTrue(elevation._valid_hosts_content(GOOD_HOSTS))
        self.assertTrue(elevation._valid_hosts_content("# only a comment\n"))
        # CRLF 是 Windows hosts 的正常行尾，必须放行（不能当注入拒掉）
        self.assertTrue(elevation._valid_hosts_content(GOOD_HOSTS.replace("\n", "\r\n")))
        self.assertTrue(elevation._valid_hosts_content("127.0.0.1 a\r\n"))

    def test_empty_rejected(self):
        for bad in ("", "   \n", None, 123):
            with self.subTest(bad=bad):
                self.assertFalse(elevation._valid_hosts_content(bad))

    def test_injection_rejected(self):
        for bad in (
            "127.0.0.1 localhost; rm -rf /\n",
            "127.0.0.1 localhost\n$(whoami) evil\n",
            "127.0.0.1 localhost`calc`\n",
            "127.0.0.1 localhost|dir\n",
            "bad host\n",
            "127.0.0.1 a\x00b\n",
            "999.999.999.999 bad\n",  # 越界 IP，写系统文件必须拒
            "1.2.3.4 good\n" * 2001,
        ):
            with self.subTest(bad=bad[:40]):
                self.assertFalse(elevation._valid_hosts_content(bad))

    def test_path_is_hardcoded(self):
        # 目标路径写死在 FILE_WRITE_JOBS，调用方传不进路径
        self.assertIn("hosts_write", elevation.FILE_WRITE_JOBS)
        target = elevation.FILE_WRITE_JOBS["hosts_write"].lower()
        self.assertIn("windows", target)
        self.assertIn("hosts", target)
        self.assertNotIn("{param}", target)

    def test_job_command_returns_empty_no_argv(self):
        # 文件写入任务不拼 argv——内容从请求文件读，不进命令行
        self.assertEqual(elevation.job_command("hosts_write", GOOD_HOSTS), ())

    def test_job_command_rejects_bad_content(self):
        with self.assertRaises(ValueError):
            elevation.job_command("hosts_write", "bad; rm -rf /")


class HostsFileWriteTests(unittest.TestCase):
    """提权写入分支：备份 fail-closed、原子写、回读核对（用临时路径注入）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pet_hosts_")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.target = os.path.join(self.tmp, "hosts")
        with open(self.target, "w", encoding="utf-8-sig") as f:
            f.write(GOOD_HOSTS)

    def test_run_file_write_with_backup(self):
        new_content = GOOD_HOSTS + "127.0.0.1 mytest.local\n"
        with patch.dict(elevation.FILE_WRITE_JOBS, {"hosts_write": self.target}):
            result = elevation._run_file_write("hosts_write", new_content)
        self.assertTrue(result["ok"])
        self.assertTrue(result["backup"])
        self.assertEqual(result["steps"][0]["returncode"], 0)
        with open(self.target, "r", encoding="utf-8-sig") as f:
            self.assertEqual(f.read(), new_content)
        self.assertTrue(os.path.isfile(result["backup"]))

    def test_backup_preserved_before_overwrite(self):
        with patch.dict(elevation.FILE_WRITE_JOBS, {"hosts_write": self.target}):
            result = elevation._run_file_write("hosts_write", "# new\n127.0.0.1 x\n")
        backup = result["backup"]
        with open(backup, "r", encoding="utf-8-sig") as f:
            self.assertEqual(f.read(), GOOD_HOSTS)

    def test_invalid_content_refused_without_write(self):
        with patch.dict(elevation.FILE_WRITE_JOBS, {"hosts_write": self.target}):
            result = elevation._run_file_write("hosts_write", "bad; rm -rf /")
        self.assertFalse(result["ok"])
        with open(self.target, "r", encoding="utf-8-sig") as f:
            self.assertEqual(f.read(), GOOD_HOSTS)


class HostsMaintenanceTests(unittest.TestCase):
    """指纹绑定：必须先查看、指纹不符拒绝、revalidate 复核、撤销走提权。"""

    def _report(self, text=GOOD_HOSTS):
        return {
            "available": True, "content": text,
            "fingerprint": environment._parse_hosts_text(text) and "fp-" + str(hash(text)),
        }

    def test_validate_requires_fingerprint(self):
        with patch("app.environment.hosts_report", return_value=self._report()):
            for bad in (
                {"content": GOOD_HOSTS},  # 没指纹
                {"content": GOOD_HOSTS, "observed_fingerprint": ""},
                {"content": GOOD_HOSTS, "observed_fingerprint": "fp-WRONG"},  # 指纹不匹配
            ):
                with self.subTest(bad=bad):
                    with self.assertRaises(ValueError):
                        maintenance.validate("edit_hosts", bad)

    def test_validate_binds_observed_fingerprint(self):
        current = self._report()
        with patch("app.environment.hosts_report", return_value=current):
            label, value = maintenance.validate(
                "edit_hosts",
                {"content": GOOD_HOSTS, "observed_fingerprint": current["fingerprint"]},
            )
        self.assertIn("hosts", label)
        self.assertEqual(value["content"], GOOD_HOSTS)
        self.assertEqual(value["current_fingerprint"], current["fingerprint"])

    def test_validate_rejects_stale_fingerprint(self):
        with patch("app.environment.hosts_report", return_value=self._report()):
            with self.assertRaises(ValueError):
                maintenance.validate(
                    "edit_hosts",
                    {"content": GOOD_HOSTS, "observed_fingerprint": "outdated-fp"},
                )

    def test_validate_rejects_unsafe_content(self):
        current = self._report()
        with patch("app.environment.hosts_report", return_value=current):
            with self.assertRaises(ValueError):
                maintenance.validate(
                    "edit_hosts",
                    {"content": "127.0.0.1 a; rm -rf /", "observed_fingerprint": current["fingerprint"]},
                )

    def test_revalidate_rechecks_current_file(self):
        current = self._report()
        value = {"content": GOOD_HOSTS, "current_fingerprint": current["fingerprint"]}
        with patch("app.environment.hosts_report", return_value=current):
            maintenance.revalidate("edit_hosts", value)  # 不抛即通过
        with patch("app.environment.hosts_report", return_value=self._report("# changed\n")):
            with self.assertRaises(ValueError):
                maintenance.revalidate("edit_hosts", value)

    def test_execute_carries_backup_for_undo(self):
        value = {"content": GOOD_HOSTS, "current_fingerprint": "fp"}
        result = {
            "job": "hosts_write", "ok": True,
            "steps": [{"returncode": 0, "output": "ok"}],
            "backup": r"C:\Windows\System32\drivers\etc\hosts.bak-20261128",
        }
        with patch.object(elevation, "run_elevated", return_value=result) as run, \
             patch("app.environment.hosts_report", return_value={
                 "available": True, "content": GOOD_HOSTS,
             }):
            out = maintenance.execute("edit_hosts", value)
        run.assert_called_once_with("hosts_write", param=GOOD_HOSTS, timeout=90.0)
        self.assertIsInstance(out, dict)
        self.assertEqual(out["backup"], result["backup"])
        self.assertIn("撤销", out["message"])

    def test_execute_requires_backup(self):
        value = {"content": GOOD_HOSTS, "current_fingerprint": "fp"}
        result = {"job": "hosts_write", "ok": True,
                  "steps": [{"returncode": 0, "output": "ok"}], "backup": None}
        with patch.object(elevation, "run_elevated", return_value=result):
            with self.assertRaises(RuntimeError):
                maintenance.execute("edit_hosts", value)

    def test_undo_restores_via_elevated_write(self):
        # 备份用 raw LF 写（newline=""），undo 读备份也是 raw（newline=""），
        # 两者一致才不会把 \n 翻成 \r\n 造成误判。
        with tempfile.NamedTemporaryFile("w", encoding="utf-8-sig", newline="", delete=False) as f:
            f.write(GOOD_HOSTS)
            backup = f.name
        try:
            value = {"result": {"backup": backup}, "content": GOOD_HOSTS}
            result = {"job": "hosts_write", "ok": True,
                      "steps": [{"returncode": 0, "output": "ok"}],
                      "backup": backup + ".new"}
            with patch.object(elevation, "run_elevated", return_value=result) as run:
                msg = maintenance.undo("edit_hosts", value)
            run.assert_called_once_with("hosts_write", param=GOOD_HOSTS, timeout=90.0)
            self.assertIn("恢复", msg)
            self.assertFalse(os.path.exists(backup))  # 旧备份删掉
        finally:
            if os.path.exists(backup):
                os.unlink(backup)

    def test_undo_missing_backup_rejected(self):
        with self.assertRaises(RuntimeError):
            maintenance.undo("edit_hosts", {"result": {"backup": r"C:\no\such\bak"}})


class HostsCapabilityTests(unittest.TestCase):
    """权限闸、工具面、可撤销、提示词指引。"""

    def test_toggle_default_off_and_configurable(self):
        with self.assertRaises(capabilities.PermissionDenied):
            capabilities.policy_from_config({}).check_toggle("edit_hosts", {})
        policy = capabilities.policy_from_config({"permissions": {"allow_edit_hosts": True}})
        policy.check_toggle("edit_hosts", {})

    def test_edit_hosts_is_undoable_and_high_risk(self):
        cap = capabilities.registry().get("edit_hosts")
        self.assertTrue(cap.undoable)
        self.assertTrue(callable(cap.undo))
        self.assertIn("edit_hosts", capabilities.high_risk_names())

    def test_view_hosts_readonly_no_side_effect(self):
        self.assertNotIn("view_hosts", prompts.SIDE_EFFECT_TOOLS)
        self.assertIn("edit_hosts", prompts.SIDE_EFFECT_TOOLS)

    def test_labels_and_prompt_guidance(self):
        self.assertEqual(prompts.TOOL_LABELS.get("view_hosts"), "查看 hosts 文件")
        self.assertEqual(prompts.TOOL_LABELS.get("edit_hosts"), "编辑 hosts 文件")
        self.assertIn("view_hosts", prompts.SYSTEM_PROMPT)
        self.assertIn("observed_fingerprint", prompts.SYSTEM_PROMPT)
        self.assertIn("撤销", prompts.SYSTEM_PROMPT)

    def test_scope_label(self):
        self.assertIn("hosts", capabilities.scope_label("edit_hosts", {}))


if __name__ == "__main__":
    unittest.main()
