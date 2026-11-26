"""系统维护闭环（Phase 3 · 短板②）的行为级回归。

判据目标是"改坏必红"：
- end_process 的白名单 / 系统关键进程 / 系统目录 / PID 绑定，每一道闸门都有
  独立的拒绝断言；把任何一道护栏改松，对应测试立刻失败。
- toggle_startup 只碰当前用户 Run，禁用后撤销能按原命令、原类型还原（往返测试）。
- network_repair 只接受固定动作，不执行任意命令。
- 4 个能力都在 Registry 注册、两处风险权威源同步、权限开关默认守规矩。

进程/注册表/命令执行用桩隔离，避免测试真的结束进程或改启动项；但被验证的是
产品代码里的判定分支本身，不是 mock 的返回值。
"""
import os
import subprocess
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    import winreg
except ImportError:  # pragma: no cover
    winreg = None

from app import actions, capabilities, elevation, maintenance


FAKE_PUTC = {
    "pid": 4242,
    "name": "chrome.exe",
    "exe": r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    "create_time": 1700000000.0,
}


def _fake_snapshot(**overrides):
    snap = dict(FAKE_PUTC)
    snap.update(overrides)
    return snap


class RegistrationTests(unittest.TestCase):
    def test_all_four_maintenance_actions_registered(self):
        names = capabilities.action_names()
        for name in ("end_process", "toggle_startup", "rebuild_index", "network_repair"):
            self.assertIn(name, names)

    def test_risk_primary_source_agrees_with_actions(self):
        # 两处风险权威源必须对维护能力一致，否则确认闸门会漂移。
        for name in ("end_process", "toggle_startup", "network_repair"):
            self.assertTrue(capabilities.is_high_risk(name), name)
            self.assertIn(name, actions.HIGH_RISK_ACTIONS)
        self.assertFalse(capabilities.is_high_risk("rebuild_index"))
        self.assertNotIn("rebuild_index", actions.HIGH_RISK_ACTIONS)

    def test_toggle_startup_is_undoable_others_not(self):
        self.assertTrue(capabilities.has_undo("toggle_startup"))
        self.assertFalse(capabilities.has_undo("end_process"))
        self.assertFalse(capabilities.has_undo("network_repair"))

    def test_scope_labels_are_specific(self):
        self.assertIn("process:", capabilities.scope_label("end_process", {"pid": 7}))
        self.assertIn("startup:", capabilities.scope_label("toggle_startup", {"name": "x"}))
        self.assertIn("network:", capabilities.scope_label("network_repair", "flush_dns"))


class EndProcessGuardTests(unittest.TestCase):
    def test_allowlisted_app_passes_validate(self):
        with patch.object(maintenance, "_process_snapshot", return_value=_fake_snapshot()), \
             patch.object(maintenance, "_self_or_ancestor", return_value=False):
            label, value = maintenance.validate(
                "end_process", {"pid": 4242, "name": "chrome.exe"}
            )
        self.assertIn("chrome.exe", label)
        self.assertEqual(value["pid"], 4242)

    def test_system_critical_process_is_refused(self):
        for critical in ("lsass.exe", "svchost.exe", "explorer.exe", "csrss.exe"):
            with self.subTest(name=critical), \
                 patch.object(maintenance, "_process_snapshot",
                              return_value=_fake_snapshot(name=critical, exe=r"C:\Windows\System32\x.exe")), \
                 patch.object(maintenance, "_self_or_ancestor", return_value=False):
                # 先把名字塞进白名单，证明即便误入白名单，关键进程闸门仍独立拒绝
                with patch.object(maintenance, "ALLOWED_END_NAMES",
                                  maintenance.ALLOWED_END_NAMES | {critical}):
                    with self.assertRaises(ValueError) as ctx:
                        maintenance.validate(
                            "end_process", {"pid": 4242, "name": critical}
                        )
                    self.assertIn("系统关键进程", str(ctx.exception))

    def test_name_not_in_allowlist_is_refused(self):
        with patch.object(maintenance, "_process_snapshot",
                          return_value=_fake_snapshot(name="mystery.exe")), \
             patch.object(maintenance, "_self_or_ancestor", return_value=False):
            with self.assertRaises(ValueError) as ctx:
                maintenance.validate("end_process", {"pid": 4242, "name": "mystery.exe"})
            self.assertIn("不在允许结束的清单", str(ctx.exception))

    def test_windows_directory_executable_is_refused(self):
        with patch.object(maintenance, "_process_snapshot",
                          return_value=_fake_snapshot(name="cmd.exe", exe=r"C:\Windows\System32\cmd.exe")), \
             patch.object(maintenance, "_self_or_ancestor", return_value=False):
            with patch.object(maintenance, "ALLOWED_END_NAMES",
                              maintenance.ALLOWED_END_NAMES | {"cmd.exe"}):
                with self.assertRaises(ValueError) as ctx:
                    maintenance.validate("end_process", {"pid": 4242, "name": "cmd.exe"})
                self.assertIn("Windows 系统目录", str(ctx.exception))

    def test_pid_name_mismatch_is_refused(self):
        with patch.object(maintenance, "_process_snapshot",
                          return_value=_fake_snapshot(name="chrome.exe")):
            with self.assertRaises(ValueError) as ctx:
                maintenance.validate("end_process", {"pid": 4242, "name": "notepad.exe"})
            self.assertIn("不匹配", str(ctx.exception))

    def test_self_or_ancestor_is_refused(self):
        with patch.object(maintenance, "_process_snapshot", return_value=_fake_snapshot()), \
             patch.object(maintenance, "_self_or_ancestor", return_value=True):
            with self.assertRaises(ValueError) as ctx:
                maintenance.validate("end_process", {"pid": 4242, "name": "chrome.exe"})
            self.assertIn("小伴自己", str(ctx.exception))

    def test_revalidate_refuses_when_target_changed(self):
        # 确认后 PID 被复用（创建时间变了）必须拒绝，这是"改坏必红"的关键判据。
        changed = _fake_snapshot(create_time=1699999999.0)
        with patch.object(maintenance, "_process_snapshot", return_value=changed):
            with self.assertRaises(ValueError) as ctx:
                maintenance.revalidate("end_process", FAKE_PUTC)
            self.assertIn("已变化", str(ctx.exception))

    def test_revalidate_passes_when_target_same(self):
        with patch.object(maintenance, "_process_snapshot",
                          return_value=_fake_snapshot()):
            label, value = maintenance.revalidate("end_process", FAKE_PUTC)
            self.assertEqual(value["pid"], 4242)


class ToggleStartupTests(unittest.TestCase):
    def setUp(self):
        # 用内存里的假注册表，验证真实的禁用→撤销往返，不碰用户机器。
        self.store = {"QQ": (r'"C:\Program Files\QQ\QQ.exe"', 1)}
        self.read_patch = patch.object(
            maintenance, "_read_hkcu_run",
            side_effect=lambda name: self.store.get(name, (None, None)),
        )
        self.delete_patch = patch.object(
            maintenance, "_delete_hkcu_run",
            side_effect=lambda name: self.store.pop(name, None),
        )
        self.write_patch = patch.object(
            maintenance, "_write_hkcu_run",
            side_effect=lambda name, command, value_type: self.store.__setitem__(
                name, (command, value_type)
            ),
        )
        self.match_patch = patch.object(
            maintenance, "_matching_startup_entry",
            side_effect=lambda name: {"name": name, "source": maintenance.RUN_SOURCE}
            if name in {"QQ", "WeChat"} else None,
        )
        for p in (self.read_patch, self.delete_patch, self.write_patch, self.match_patch):
            p.start()
            self.addCleanup(p.stop)

    def test_disable_only_accepts_real_current_user_run_entry(self):
        with self.assertRaises(ValueError) as ctx:
            maintenance.validate("toggle_startup", {"name": "NotAnEntry"})
        self.assertIn("注册表", str(ctx.exception))

    def test_enable_is_refused(self):
        with self.assertRaises(ValueError) as ctx:
            maintenance.validate(
                "toggle_startup", {"name": "QQ", "action": "enable"}
            )
        self.assertIn("撤销", str(ctx.exception))

    def test_disable_then_undo_restores_exact_command_and_type(self):
        original_command, original_type = self.store["QQ"]
        label, value = maintenance.validate("toggle_startup", {"name": "QQ"})
        self.assertIn("QQ", label)

        execute_result = maintenance.execute("toggle_startup", value)
        self.assertIn("已禁用", execute_result)
        self.assertNotIn("QQ", self.store)
        verified, _note = maintenance.verify("toggle_startup", value)
        self.assertTrue(verified)

        restored = maintenance.undo("toggle_startup", value)
        self.assertIn("已恢复", restored)
        self.assertEqual(self.store["QQ"], (original_command, original_type))

    def test_revalidate_refuses_when_command_changed(self):
        _label, value = maintenance.validate("toggle_startup", {"name": "QQ"})
        self.store["QQ"] = ('"C:\\other.exe"', 1)
        with self.assertRaises(ValueError) as ctx:
            maintenance.revalidate("toggle_startup", value)
        self.assertIn("已变化", str(ctx.exception))

    def test_undo_refuses_to_overwrite_existing_entry(self):
        _label, value = maintenance.validate("toggle_startup", {"name": "QQ"})
        # 模拟用户自己把启动项加回去了：撤销不能覆盖
        self.store["QQ"] = ("user restored", 2)
        with self.assertRaises(ValueError) as ctx:
            maintenance.undo("toggle_startup", value)
        self.assertIn("拒绝覆盖", str(ctx.exception))


@unittest.skipUnless(os.name == "nt" and winreg is not None, "Windows registry test")
class RealRegistryRoundTripTests(unittest.TestCase):
    """真 winreg 往返：禁用→撤销必须按原命令、原类型写回自建测试键。

    用桩测试时 _write_hkcu_run 被 mock 掉，SetValueEx 的实现缺陷发现不了。
    这里把 RUN_KEY 指到临时自建键，跑真实读写，不碰用户的真实启动项。
    """

    def setUp(self):
        self.test_key = r"Software\XiaobanAITest\MaintenanceRun"
        self.original_run_key = maintenance.RUN_KEY
        maintenance.RUN_KEY = self.test_key
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, self.test_key)
        except OSError:
            pass
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.test_key) as key:
            # REG_EXPAND_SZ(2)：专门验证撤销按原类型还原，而不是一律写 REG_SZ
            winreg.SetValueEx(key, "TestApp", 0, winreg.REG_EXPAND_SZ, r"%LOCALAPPDATA%\test.exe")

    def tearDown(self):
        maintenance.RUN_KEY = self.original_run_key
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, self.test_key)
        except OSError:
            pass

    def test_disable_then_undo_writes_back_exact_type_and_command(self):
        match_patch = patch.object(
            maintenance, "_matching_startup_entry",
            return_value={"name": "TestApp", "source": maintenance.RUN_SOURCE},
        )
        match_patch.start()
        self.addCleanup(match_patch.stop)

        original_command, original_type = maintenance._read_hkcu_run("TestApp")
        self.assertEqual(original_type, winreg.REG_EXPAND_SZ)

        _label, value = maintenance.validate("toggle_startup", {"name": "TestApp"})
        maintenance.execute("toggle_startup", value)
        self.assertEqual(maintenance._read_hkcu_run("TestApp"), (None, None))

        maintenance.undo("toggle_startup", value)
        restored_command, restored_type = maintenance._read_hkcu_run("TestApp")
        self.assertEqual(restored_command, original_command)
        self.assertEqual(restored_type, original_type, "撤销必须按原注册表类型写回")


class NetworkRepairTests(unittest.TestCase):
    def test_only_known_actions_accepted(self):
        for bad in ("format_c:", "shutdown", "", None, {"x": 1}, ["flush_dns"], 1):
            with self.subTest(action=bad):
                with self.assertRaises(ValueError):
                    maintenance.validate("network_repair", {"action": bad})

    @staticmethod
    def _completed(returncode):
        return subprocess.CompletedProcess([], returncode, "", "")

    def _run_fixed_commands(self, fake_run):
        """v0.49.0 起命令经提权通道执行。这里按「已是管理员权限」走原地执行，
        并把真正跑命令的那一步换成替身——测试绝不弹系统授权窗口。"""
        return (
            patch.object(elevation, "is_elevated", return_value=True),
            patch.object(maintenance.subprocess, "run", side_effect=fake_run),
        )

    def test_flush_dns_uses_fixed_command_no_shell(self):
        label, value = maintenance.validate("network_repair", {"action": "flush_dns"})
        self.assertIn("DNS", label)

        captured = {}

        def fake_run(command, **kwargs):
            captured["command"] = command
            captured["kwargs"] = kwargs
            return self._completed(0)

        no_prompt, stub = self._run_fixed_commands(fake_run)
        with no_prompt, stub:
            result = maintenance.execute("network_repair", value)
        self.assertEqual(captured["command"], ["ipconfig", "/flushdns"])
        self.assertIs(captured["kwargs"]["shell"], False)
        self.assertIn("flushdns", result)

    def test_renew_ip_runs_release_then_renew(self):
        _label, value = maintenance.validate("network_repair", {"action": "renew_ip"})
        calls = []

        def fake_run(command, **kwargs):
            calls.append(command)
            return self._completed(0)

        no_prompt, stub = self._run_fixed_commands(fake_run)
        with no_prompt, stub:
            maintenance.execute("network_repair", value)
        self.assertEqual(
            calls, [["ipconfig", "/release"], ["ipconfig", "/renew"]]
        )

    def test_nonzero_returncode_raises(self):
        _label, value = maintenance.validate("network_repair", {"action": "flush_dns"})
        no_prompt, stub = self._run_fixed_commands(lambda command, **kwargs: self._completed(1))
        with no_prompt, stub:
            with self.assertRaises(RuntimeError):
                maintenance.execute("network_repair", value)


class RebuildIndexTests(unittest.TestCase):
    def test_rejects_extra_arguments(self):
        with self.assertRaises(ValueError):
            maintenance.validate("rebuild_index", {"root": "C:\\"})

    def test_verify_checks_fresh_timestamp(self):
        import time as _time

        fresh = {"last_scan": _time.time() - 5, "indexed_count": 12}
        stale = {"last_scan": _time.time() - 9999, "indexed_count": 12}
        fake_index = unittest.mock.Mock()
        fake_index.status.side_effect = lambda: dict(fresh)
        with patch.object(maintenance.file_index, "FileIndex", return_value=fake_index):
            ok, _note = maintenance.verify("rebuild_index", {})
        self.assertTrue(ok)

        fake_index.status.side_effect = lambda: dict(stale)
        with patch.object(maintenance.file_index, "FileIndex", return_value=fake_index):
            ok, _note = maintenance.verify("rebuild_index", {})
        self.assertFalse(ok)


class PermissionGateTests(unittest.TestCase):
    def test_maintenance_fix_actions_default_off(self):
        policy = capabilities.policy_from_config({})
        for name in ("end_process", "toggle_startup", "network_repair"):
            with self.subTest(name=name), self.assertRaises(capabilities.PermissionDenied):
                capabilities.validate(name, {}, policy=policy)

    def test_rebuild_index_default_on(self):
        policy = capabilities.policy_from_config({})
        capabilities.validate("rebuild_index", {}, policy=policy)  # 不应抛

    def test_enabled_policy_allows_validate(self):
        policy = capabilities.policy_from_config({
            "permissions": {
                "allow_end_process": True,
                "allow_toggle_startup": True,
                "allow_network_repair": True,
            }
        })
        # 权限过闸门后，由引擎参数校验决定下一步；这里只断言不是 PermissionDenied。
        with patch.object(maintenance, "_process_snapshot", return_value=_fake_snapshot()), \
             patch.object(maintenance, "_self_or_ancestor", return_value=False):
            capabilities.validate(
                "end_process", {"pid": 4242, "name": "chrome.exe"}, policy=policy
            )
        with patch.object(maintenance, "_matching_startup_entry", return_value={"name": "QQ"}), \
             patch.object(maintenance, "_read_hkcu_run", return_value=(r"C:\q.exe", 1)):
            capabilities.validate("toggle_startup", {"name": "QQ"}, policy=policy)
        capabilities.validate(
            "network_repair", {"action": "flush_dns"}, policy=policy
        )


class TopProcessesNameFilterTests(unittest.TestCase):
    """get_top_processes 按名称查询（真库）：空闲进程 CPU≈0 进不了 CPU 排名，
    end_process 前必须能按名称拿到真实 PID。"""

    def test_name_filter_finds_running_process(self):
        from app.environment import top_processes_with_pid

        found = top_processes_with_pid(n=10, name_filter="python")
        self.assertTrue(found, "按名称应能找到 python 自身进程")
        for entry in found:
            self.assertIn("name", entry)
            self.assertIn("pid", entry)
            self.assertIsInstance(entry["pid"], int)
            self.assertGreater(entry["pid"], 0)

    def test_name_filter_case_insensitive(self):
        from app.environment import top_processes_with_pid

        lower = top_processes_with_pid(n=10, name_filter="python")
        upper = top_processes_with_pid(n=10, name_filter="PYTHON")
        self.assertEqual(len(lower), len(upper))

    def test_name_filter_no_match_returns_empty(self):
        from app.environment import top_processes_with_pid

        self.assertEqual(
            top_processes_with_pid(n=10, name_filter="no-such-app-xyz"), []
        )

    def test_cpu_path_keeps_cpu_percent(self):
        from app.environment import top_processes_with_pid

        by_cpu = top_processes_with_pid(n=3)
        for entry in by_cpu:
            self.assertIsNotNone(entry["cpu_percent"])


if __name__ == "__main__":
    unittest.main()
