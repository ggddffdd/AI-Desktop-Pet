# -*- coding: utf-8 -*-
"""v0.21.0 端到端：真子进程派单 → 真回执 → 真通信录落盘 → 真设置往返。

判据只验证闭环与护栏；外部 Agent 用隔离的真 Python 子进程代替（不是 mock），
另有一次真 dsh headless 探活（失败只记录为 SKIP-PROBE，不冒充通过）。
"""
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication

from app import agent_registry as ar
from app import capabilities
from app import config as cfg
from app import delegate_cli as dc
from app.settings_panel import SettingsPanel

PY = sys.executable

# 一个真外部 Agent：把收到的任务原文回显到 stdout，退出码 0。
FAKE_AGENT = (
    "import sys\n"
    "task = sys.argv[-1]\n"
    "print('AGENT-GOT:' + task)\n"
    "print('AGENT-DONE', file=sys.stderr)\n"
)
# 一个真失败 Agent：退出码非 0。
FAIL_AGENT = (
    "import sys\n"
    "print('boom', file=sys.stderr)\n"
    "sys.exit(7)\n"
)


class _Pet:
    pet_size = 136
    opacity = 0.92
    always_on_top = True
    hotkey_ok = True
    pet_name = "xuegao"

    def apply_hotkey(self, value):
        return True, "ok"

    def apply_appearance(self, **kwargs):
        pass

    def apply_skin(self, name):
        return True


class _Chat:
    def apply_config(self, value):
        self.config = value

    def log_audit_event(self, *args, **kwargs):
        return True


class _Voice:
    def set_enabled(self, value):
        pass

    def set_always_on_top(self, value):
        pass


class _Watcher:
    def set_enabled(self, value):
        pass


class DelegateE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qapp = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="e2e-delegate-")
        # 设置往返判据会经真实 SettingsPanel._save() 写真实 config.json，
        # 先字节级备份、测后还原，避免端到端测试污染大哥的真实配置。
        self._config_backup = None
        if os.path.isfile(cfg.CONFIG_PATH):
            with open(cfg.CONFIG_PATH, "rb") as fh:
                self._config_backup = fh.read()
            self.addCleanup(self._restore_config)
        self.work = os.path.join(self.tmp, "work")
        os.makedirs(self.work, exist_ok=True)
        self.registry_path = os.path.join(self.tmp, "agents.json")
        self.reg = ar.AgentRegistry(self.registry_path)
        self.ok_script = os.path.join(self.tmp, "ok_agent.py")
        self.fail_script = os.path.join(self.tmp, "fail_agent.py")
        with open(self.ok_script, "w", encoding="utf-8") as handle:
            handle.write(FAKE_AGENT)
        with open(self.fail_script, "w", encoding="utf-8") as handle:
            handle.write(FAIL_AGENT)

    def _restore_config(self):
        with open(cfg.CONFIG_PATH, "wb") as fh:
            fh.write(self._config_backup)

    def _register(self, agent_id, script):
        return self.reg.register({
            "id": agent_id,
            "name": agent_id,
            "command": PY,
            "args_template": script + " {{task}}",
            "work_dir": self.work,
            "category": "命令行 · 测试",
            "enabled": True,
        })

    def _client(self, timeout=30):
        return dc.DelegateClient(self.reg, timeout=timeout)

    def test_real_subprocess_dispatch_and_receipt(self):
        self._register("ok_agent", self.ok_script)
        client = self._client()
        label, value = client.plan("ok_agent", "统计 D 盘文件")
        self.assertIn("ok_agent", label)
        result = client.execute(value)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["exit_code"], 0)
        self.assertIn("AGENT-GOT:统计 D 盘文件", result["stdout"])
        self.assertIn("AGENT-DONE", result["stderr"])
        ok, msg = client.verify(value, result)
        self.assertTrue(ok, msg)

    def test_registry_survives_reopen(self):
        self._register("ok_agent", self.ok_script)
        reg2 = ar.AgentRegistry(self.registry_path)
        self.assertEqual(reg2.resolve("ok_agent")["command"], PY)
        self.assertTrue(reg2.resolve("ok_agent")["enabled"])

    def test_real_failure_exit_code_is_not_success(self):
        self._register("fail_agent", self.fail_script)
        client = self._client()
        _label, value = client.plan("fail_agent", "故意失败")
        result = client.execute(value)
        self.assertFalse(result["ok"])
        self.assertEqual(result["exit_code"], 7)
        self.assertIn("boom", result["stderr"])
        ok, msg = client.verify(value, result)
        self.assertFalse(ok)
        self.assertIn("退出码 7", msg)

    def test_real_unregistered_and_disabled_refused_without_spawn(self):
        client = self._client()
        # 未登记且 PATH 上找不到的名字：如实拒绝（真 which 探测）。
        with self.assertRaises(KeyError):
            client.plan("never_registered_zz", "做点事")
        self._register("off_agent", self.ok_script)
        self.reg.set_enabled("off_agent", False)
        with self.assertRaises(PermissionError):
            client.plan("off_agent", "做点事")

    def test_real_auto_discovery_via_path(self):
        """真 PATH 自动发现：登记 python（若本机有），无需预先登记即可点名。"""
        import shutil
        if not shutil.which("python"):
            self.skipTest("python 不在 PATH，跳过自动发现判据")
        client = self._client()
        label, value = client.plan("python", "probe")
        self.assertIn("自动发现", label)
        record = self.reg.get("python")
        self.assertTrue(os.path.isabs(record["command"]))
        self.assertTrue(record["enabled"])
        self.assertEqual(record["args_template"], "{{task}}")

    def test_real_cancel_kills_running_process_and_reports_honestly(self):
        """真叫停：派一个睡 60 秒的真进程，从另一线程叫停，验证进程真死、回执如实。"""
        import threading
        import time
        sleeper = os.path.join(self.tmp, "sleeper.py")
        with open(sleeper, "w", encoding="utf-8") as fh:
            fh.write("import time\nprint('SLEEPING', flush=True)\ntime.sleep(60)\n")
        self._register("sleeper", sleeper)
        client = self._client(timeout=60)
        _label, value = client.plan("sleeper", "长任务")
        box = {}

        def run():
            box["result"] = client.execute(value)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        for _ in range(100):
            if client.running():
                break
            time.sleep(0.05)
        self.assertIn("sleeper", client.running())
        self.assertEqual(client.stop("sleeper"), ["sleeper"])
        thread.join(timeout=15)
        self.assertFalse(thread.is_alive(), "叫停后 15 秒内执行线程应已返回")
        result = box["result"]
        self.assertTrue(result["cancelled"])
        self.assertFalse(result["ok"])
        ok, msg = client.verify(value, result)
        self.assertFalse(ok)
        self.assertIn("叫停", msg)
        self.assertEqual(client.running(), [])

    def test_settings_toggle_drives_client_configuration(self):
        seen = []

        def reconfigure(config):
            seen.append(config)
            if config.get("permissions", {}).get("allow_delegate_cli"):
                dc.configure(self._client())
            else:
                dc.configure(None)

        panel = SettingsPanel(
            _Pet(), _Chat(), _Voice(), fullscreen_watcher=_Watcher(),
            delegate_reconfigure=reconfigure,
        )
        self.addCleanup(panel.close)
        panel.allow_delegate_cli_check.setChecked(True)
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            panel._save()
        self.assertIsNotNone(dc.client())
        self.assertTrue(seen[0]["permissions"]["allow_delegate_cli"])
        panel.allow_delegate_cli_check.setChecked(False)
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            panel._save()
        dc.configure(None)
        with self.assertRaises(dc.DelegateError):
            dc.validate("delegate_cli", {"agent": "ok_agent", "task": "做点事"})

    def test_capability_goes_through_real_registry(self):
        self._register("ok_agent", self.ok_script)
        dc.configure(self._client())
        try:
            policy = capabilities.policy_from_config({
                "permissions": {"allow_delegate_cli": True}
            })
            label, value = capabilities.validate(
                "delegate_cli", {"agent": "ok_agent", "task": "走完整链路"}, policy=policy
            )
            self.assertIn("ok_agent", label)
            result = capabilities.execute("delegate_cli", value)
            self.assertTrue(result["ok"])
            ok, msg = capabilities.verify("delegate_cli", value)
            self.assertTrue(ok, msg)
        finally:
            dc.configure(None)

    def test_dsh_headless_probe_is_honest(self):
        """真 dsh 探活：能起就验证回执结构，起不来只如实记录不冒充通过。"""
        import shutil
        # Windows 上 dsh 的 PATH 入口是 dsh.cmd（npm 装包生成），要登记这个真名。
        command = shutil.which("dsh.cmd") or shutil.which("dsh")
        if not command:
            self.skipTest("dsh 不在 PATH，跳过真机探活")
        probe = ar.AgentRegistry(os.path.join(self.tmp, "probe.json"))
        probe.register({
            "id": "dsh", "name": "dsh", "command": command,
            "args_template": "--version {{task}}",
            "work_dir": self.work, "category": "命令行 · 真机探针",
            "enabled": True,
        })
        client = dc.DelegateClient(probe, timeout=25)
        _label, value = client.plan("dsh", "probe")
        try:
            result = client.execute(value)
        except Exception as exc:
            self.skipTest(f"真 dsh 未能启动，如实跳过：{exc}")
        self.assertIn("exit_code", result)
        self.assertIn("stdout", result)
        self.assertEqual(result["agent_id"], "dsh")


if __name__ == "__main__":
    unittest.main(verbosity=2)
