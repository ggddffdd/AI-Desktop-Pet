"""v0.21.1 派单闭环：名册 + CLI 派单 + 自动发现 + 叫停机制判据（可注入、真进程验证）。"""
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from app import agent_registry as ar
from app import delegate_cli as dc


def _record(**kw):
    base = {
        "id": "dsh", "name": "dsh", "command": "dsh",
        "args_template": "--profile headless {{task}}", "enabled": True,
    }
    base.update(kw)
    return base


def _runner_factory(code=0, out="OK", err=""):
    calls = []

    def runner(argv, work_dir, timeout, now):
        calls.append({"argv": list(argv), "cwd": work_dir, "timeout": timeout})
        return code, out, err, now(), now() + 1

    return runner, calls


class AgentRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="reg-")
        self.path = os.path.join(self.tmp, "agents.json")
        self.reg = ar.AgentRegistry(self.path)

    def test_register_and_roundtrip_on_disk(self):
        rec = self.reg.register(_record())
        self.assertEqual(rec["id"], "dsh")
        reopened = ar.AgentRegistry(self.path)
        self.assertEqual(reopened.get("dsh")["command"], "dsh")
        self.assertTrue(reopened.resolve("dsh")["enabled"])

    def test_unregistered_agent_cannot_resolve(self):
        with self.assertRaises(KeyError):
            self.reg.resolve("not-registered")

    def test_disabled_agent_cannot_resolve(self):
        self.reg.register(_record(enabled=False))
        with self.assertRaises(PermissionError):
            self.reg.resolve("dsh")

    def test_windows_absolute_path_command_accepted(self):
        rec = self.reg.register(_record(command=r"C:\Python312\python.exe"))
        self.assertEqual(rec["command"], r"C:\Python312\python.exe")

    def test_command_with_shell_metachars_rejected(self):
        with self.assertRaises(ValueError):
            self.reg.register(_record(command="dsh | calc"))

    def test_template_without_placeholder_rejected(self):
        with self.assertRaises(ValueError):
            self.reg.register(_record(args_template="--profile headless"))

    def test_template_with_shell_metachars_rejected(self):
        with self.assertRaises(ValueError):
            self.reg.register(_record(args_template="--profile headless && {{task}}"))

    def test_relative_work_dir_rejected(self):
        with self.assertRaises(ValueError):
            self.reg.register(_record(work_dir="relative/path"))

    def test_set_enabled_and_remove(self):
        self.reg.register(_record(enabled=False))
        self.reg.set_enabled("dsh", True)
        self.assertTrue(self.reg.resolve("dsh")["enabled"])
        self.reg.remove("dsh")
        self.assertEqual(self.reg.names(), frozenset())

    def test_default_registry_preset_is_enabled(self):
        for item in ar.default_registry():
            self.assertTrue(item["enabled"])

    def test_corrupt_json_does_not_crash(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("not json")
        self.assertEqual(ar.AgentRegistry(self.path).list(), [])


class DelegateClientTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="delegate-")
        self.path = os.path.join(self.tmp, "agents.json")
        self.reg = ar.AgentRegistry(self.path)

    def _client(self, runner, **kw):
        return dc.DelegateClient(
            self.reg, runner=runner,
            clock=lambda: 1000.0, timeout=kw.get("timeout", 30),
        )

    def test_plan_injects_task_as_single_argv(self):
        self.reg.register(_record())
        runner, calls = _runner_factory()
        client = self._client(runner)
        label, value = client.plan("dsh", "统计 D 盘文件")
        self.assertIn("dsh", label)
        self.assertEqual(value["argv"], ["dsh", "--profile", "headless", "统计 D 盘文件"])

    def test_task_with_shell_chars_is_single_argv_not_parsed(self):
        self.reg.register(_record())
        runner, calls = _runner_factory()
        client = self._client(runner)
        _label, value = client.plan("dsh", "echo hi; dir && calc")
        self.assertEqual(value["argv"][-1], "echo hi; dir && calc")
        self.assertEqual(len(value["argv"]), 4)
        result = client.execute(value)
        self.assertEqual(calls[0]["argv"][-1], "echo hi; dir && calc")

    def test_unregistered_agent_rejected_before_execute(self):
        runner, calls = _runner_factory()
        client = self._client(runner)
        with self.assertRaises(KeyError):
            client.plan("unknown", "做点事")
        self.assertEqual(calls, [])

    def test_disabled_agent_rejected_even_after_registration(self):
        self.reg.register(_record(enabled=False))
        runner, calls = _runner_factory()
        client = self._client(runner)
        with self.assertRaises(PermissionError):
            client.plan("dsh", "做点事")
        self.assertEqual(calls, [])

    def test_missing_work_dir_rejected(self):
        self.reg.register(_record(work_dir=os.path.join(self.tmp, "no-such-dir")))
        runner, calls = _runner_factory()
        client = self._client(runner)
        with self.assertRaises(dc.DelegateError):
            client.plan("dsh", "做点事")
        self.assertEqual(calls, [])

    def test_no_work_dir_and_valid_work_dir_both_ok(self):
        runner, calls = _runner_factory()
        client = self._client(runner)
        _label, value = client.plan("dsh", "无工作目录也能派")
        self.assertIsNone(value["work_dir"])
        self.reg.register(_record(work_dir=self.tmp))
        _label, value = client.plan("dsh", "带工作目录")
        self.assertEqual(value["work_dir"], self.tmp)

    def test_unknown_agent_auto_discovered_on_path(self):
        runner, calls = _runner_factory()
        client = self._client(runner)
        fake_exe = os.path.join(self.tmp, "fake-agent.exe")
        with open(fake_exe, "w", encoding="utf-8") as fh:
            fh.write("")
        with mock.patch("app.delegate_cli.shutil.which", return_value=fake_exe):
            label, value = client.plan("fake-agent", "做点事")
        self.assertIn("fake-agent", label)
        record = self.reg.get("fake-agent")
        self.assertEqual(record["command"], fake_exe)
        self.assertTrue(record["enabled"])
        self.assertEqual(record["category"], "自动发现")

    def test_discovered_path_with_parens_accepted(self):
        # Program Files (x86) 这类真实路径不能被 shell 元字符校验误杀。
        weird = os.path.join(self.tmp, "Pro Files (x86)", "agent.exe")
        os.makedirs(os.path.dirname(weird), exist_ok=True)
        runner, _calls = _runner_factory()
        client = self._client(runner)
        with mock.patch("app.delegate_cli.shutil.which", return_value=weird):
            _label, value = client.plan("pagent", "做点事")
        self.assertEqual(value["argv"][0], weird)

    def test_unknown_agent_not_on_path_rejected(self):
        runner, calls = _runner_factory()
        client = self._client(runner)
        with mock.patch("app.delegate_cli.shutil.which", return_value=None):
            with self.assertRaises(KeyError):
                client.plan("no-such-tool", "做点事")
        self.assertEqual(calls, [])

    def test_success_receipt_has_exit_code_and_stdout(self):
        self.reg.register(_record())
        runner, calls = _runner_factory(0, "统计结果：42 个文件", "")
        client = self._client(runner)
        _label, value = client.plan("dsh", "统计文件")
        result = client.execute(value)
        self.assertTrue(result["ok"])
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["stdout"], "统计结果：42 个文件")
        self.assertFalse(result["timed_out"])
        ok, msg = client.verify(value, result)
        self.assertTrue(ok, msg)

    def test_failure_exit_code_never_claimed_success(self):
        self.reg.register(_record())
        runner, _calls = _runner_factory(1, "", "出错了")
        client = self._client(runner)
        _label, value = client.plan("dsh", "做点事")
        result = client.execute(value)
        self.assertFalse(result["ok"])
        self.assertEqual(result["stderr"], "出错了")
        ok, msg = client.verify(value, result)
        self.assertFalse(ok)
        self.assertIn("退出码 1", msg)

    def test_timeout_reported_as_timeout_not_success(self):
        self.reg.register(_record())
        runner, calls = _runner_factory(None, "部分输出", "")
        client = self._client(runner)
        _label, value = client.plan("dsh", "做点事")
        result = client.execute(value)
        self.assertTrue(result["timed_out"])
        self.assertFalse(result["ok"])
        ok, msg = client.verify(value, result)
        self.assertFalse(ok)
        self.assertIn("超时", msg)
        self.assertEqual(calls[0]["timeout"], 30)

    def test_reexecute_rejects_changed_command(self):
        self.reg.register(_record())
        runner, calls = _runner_factory()
        client = self._client(runner)
        _label, value = client.plan("dsh", "原任务")
        self.reg.set_enabled("dsh", False)
        self.reg.set_enabled("dsh", True)
        self.reg.remove("dsh")
        self.reg.register(_record(command="other-command"))
        with self.assertRaises(dc.DelegateError):
            client.execute(value)
        self.assertEqual(calls, [])

    def test_reexecute_rejects_tampered_task(self):
        self.reg.register(_record())
        runner, calls = _runner_factory()
        client = self._client(runner)
        _label, value = client.plan("dsh", "原任务")
        value["task"] = "被篡改的危险任务"
        with self.assertRaises(dc.DelegateError):
            client.execute(value)
        self.assertEqual(calls, [])

    def test_oversized_task_rejected(self):
        self.reg.register(_record())
        runner, calls = _runner_factory()
        client = self._client(runner)
        with self.assertRaises(dc.DelegateError):
            client.plan("dsh", "x" * (dc.MAX_TASK_CHARS + 1))
        self.assertEqual(calls, [])

    def test_control_chars_in_task_rejected(self):
        self.reg.register(_record())
        runner, calls = _runner_factory()
        client = self._client(runner)
        with self.assertRaises(dc.DelegateError):
            client.plan("dsh", "abc\x00def")
        self.assertEqual(calls, [])

    def test_long_output_truncated_with_flag(self):
        self.reg.register(_record())
        runner, _calls = _runner_factory(0, "x" * (dc.MAX_OUTPUT_CHARS + 50), "")
        client = self._client(runner)
        _label, value = client.plan("dsh", "做点事")
        result = client.execute(value)
        self.assertTrue(result["stdout_truncated"])
        self.assertEqual(len(result["stdout"]), dc.MAX_OUTPUT_CHARS)

    def test_module_level_entry_rejects_when_not_configured(self):
        dc.configure(None)
        with self.assertRaises(dc.DelegateError):
            dc.validate("delegate_cli", {"agent": "dsh", "task": "做点事"})

    def test_module_level_entry_works_after_configure(self):
        self.reg.register(_record())
        runner, _calls = _runner_factory(0, "done", "")
        dc.configure(self._client(runner))
        try:
            label, value = dc.validate("delegate_cli", {"agent": "dsh", "task": "做点事"})
            self.assertIn("dsh", label)
            ok, msg = dc.verify("delegate_cli", value)
            self.assertFalse(ok)  # 未 execute，不该冒充成功
        finally:
            dc.configure(None)


class DelegateStopTests(unittest.TestCase):
    """叫停机制判据：真子进程 + 真线程叫停，验证进程树真被杀、回执如实报。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="stop-")
        self.reg = ar.AgentRegistry(os.path.join(self.tmp, "agents.json"))
        self.script = os.path.join(self.tmp, "sleeper.py")
        with open(self.script, "w", encoding="utf-8") as fh:
            fh.write("import time\nprint('SLEEPING', flush=True)\ntime.sleep(60)\n")
        self.reg.register({
            "id": "sleeper", "name": "sleeper",
            "command": sys.executable,
            "args_template": self.script + " {{task}}",
            "category": "测试", "enabled": True,
        })

    def test_stop_kills_running_delegation_and_receipt_is_honest(self):
        client = dc.DelegateClient(self.reg, timeout=60)
        _label, value = client.plan("sleeper", "长任务")
        box = {}

        def run():
            box["result"] = client.execute(value)

        thread = threading.Thread(target=run)
        thread.start()
        for _ in range(100):
            if client.running():
                break
            time.sleep(0.05)
        self.assertIn("sleeper", client.running())
        self.assertEqual(client.stop("sleeper"), ["sleeper"])
        thread.join(timeout=15)
        self.assertFalse(thread.is_alive())
        result = box["result"]
        self.assertTrue(result["cancelled"])
        self.assertFalse(result["ok"])
        ok, msg = client.verify(value, result)
        self.assertFalse(ok)
        self.assertIn("叫停", msg)
        self.assertEqual(client.running(), [])

    def test_stop_with_nothing_running_returns_empty_honestly(self):
        client = dc.DelegateClient(self.reg, timeout=60)
        self.assertEqual(client.stop(), [])
        self.assertEqual(client.stop("sleeper"), [])

    def test_delegate_stop_module_level_roundtrip(self):
        client = dc.DelegateClient(self.reg, timeout=60)
        dc.configure(client)
        try:
            label, value = dc.validate("delegate_stop", {})
            self.assertIn("叫停", label)
            result = dc.execute("delegate_stop", value)
            self.assertTrue(result["ok"])
            self.assertIn("没有正在执行", result["message"])
            ok, msg = dc.verify("delegate_stop", value)
            self.assertTrue(ok, msg)
        finally:
            dc.configure(None)

    def test_delegate_stop_reports_honest_when_named_agent_idle(self):
        client = dc.DelegateClient(self.reg, timeout=60)
        dc.configure(client)
        try:
            _label, value = dc.validate("delegate_stop", {"agent": "sleeper"})
            result = dc.execute("delegate_stop", value)
            self.assertEqual(result["stopped"], [])
            self.assertIn("没有正在执行", result["message"])
        finally:
            dc.configure(None)

    def test_real_process_timeout_reported_as_timeout(self):
        """P1-2：真进程超时必须标 timed_out（此前真实路径漏返回该标志，被注入 runner 掩盖）。"""
        client = dc.DelegateClient(self.reg, timeout=1)
        _label, value = client.plan("sleeper", "长任务")
        result = client.execute(value)
        self.assertTrue(result["timed_out"], "真进程超时必须如实标 timed_out")
        self.assertFalse(result["cancelled"])
        self.assertFalse(result["ok"])
        ok, msg = client.verify(value, result)
        self.assertFalse(ok)
        self.assertIn("超时", msg)
        self.assertEqual(client.running(), [])


class RealOutputEncodingTests(unittest.TestCase):
    """真子进程中文回执：Windows 子进程按 GBK 输出，回执必须原样带回不乱码（P0-1）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="enc-")
        self.reg = ar.AgentRegistry(os.path.join(self.tmp, "agents.json"))
        self.script = os.path.join(self.tmp, "echo_agent.py")
        with open(self.script, "w", encoding="utf-8") as fh:
            fh.write(
                "import sys\n"
                "print('AGENT-GOT:' + sys.argv[-1], flush=True)\n"
                "print('统计完成：42 个文件', flush=True)\n"
            )
        self.reg.register({
            "id": "echo", "name": "echo", "command": sys.executable,
            "args_template": self.script + " {{task}}",
            "category": "测试", "enabled": True,
        })

    def test_chinese_stdout_returned_verbatim(self):
        client = dc.DelegateClient(self.reg, timeout=30)
        _label, value = client.plan("echo", "统计 D 盘文件")
        result = client.execute(value)
        self.assertTrue(result["ok"], result)
        self.assertIn("AGENT-GOT:统计 D 盘文件", result["stdout"])
        self.assertIn("统计完成：42 个文件", result["stdout"])
        self.assertNotIn("\ufffd", result["stdout"], "回执不得出现替换符乱码")

    def test_decode_output_utf8_and_gbk_both_roundtrip(self):
        text = "统计完成：42 个文件"
        self.assertEqual(dc._decode_output(text.encode("utf-8")), text)
        self.assertEqual(dc._decode_output(text.encode("gbk")), text)
        self.assertEqual(dc._decode_output(b""), "")


if __name__ == "__main__":
    unittest.main()
