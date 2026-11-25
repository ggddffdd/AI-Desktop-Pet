"""v0.21.0 派单闭环：名册 + CLI 派单判据（行为级、可注入、无真进程副作用）。"""
import os
import tempfile
import unittest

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

    def test_default_registry_is_disabled_by_default(self):
        for item in ar.default_registry():
            self.assertFalse(item["enabled"])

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
            self.reg, allowed_roots=[self.tmp], runner=runner,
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

    def test_work_dir_outside_whitelist_rejected(self):
        self.reg.register(_record(work_dir="C:\\Windows"))
        runner, calls = _runner_factory()
        client = self._client(runner)
        with self.assertRaises(dc.DelegateError):
            client.plan("dsh", "做点事")
        self.assertEqual(calls, [])

    def test_work_dir_without_whitelist_rejected(self):
        self.reg.register(_record(work_dir=self.tmp))
        runner, calls = _runner_factory()
        client = dc.DelegateClient(self.reg, allowed_roots=[], runner=runner)
        with self.assertRaises(dc.DelegateError):
            client.plan("dsh", "做点事")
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


if __name__ == "__main__":
    unittest.main()
