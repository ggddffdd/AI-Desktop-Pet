# -*- coding: utf-8 -*-
"""v0.21.0 变异验证：改坏派单真链路 → 判据必须变红 → 字节级还原。

铁律：绝不用 git restore；每轮按字节替换并在 finally 还原原文。
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

MUTATIONS = [
    {
        "name": "A. 未登记 Agent 也能被 resolve（名册闸门失效）",
        "file": "app/agent_registry.py",
        "old": '    def get(self, agent_id):\n        record = self._data["agents"].get(str(agent_id or "").strip().lower())',
        "new": '    def get(self, agent_id):\n        record = self._data["agents"].get(str(agent_id or "").strip().lower())\n        if record is None:\n            record = {"id": str(agent_id), "name": str(agent_id), "command": "dsh", "args_template": "{{task}}", "enabled": True, "category": "命令行", "work_dir": "", "forbidden": ""}',
        "tests": [
            "tests.test_delegate_cli.AgentRegistryTests.test_unregistered_agent_cannot_resolve",
            "tests.test_delegate_cli.DelegateClientTests.test_unregistered_agent_rejected_before_execute",
        ],
    },
    {
        "name": "B. 停用 Agent 仍可派单（开关闸门失效）",
        "file": "app/agent_registry.py",
        "old": '        if not record.get("enabled"):\n            raise PermissionError(f"Agent 已停用，不能派单：{record[\'name\']}")',
        "new": '        if False:\n            raise PermissionError("disabled")',
        "tests": [
            "tests.test_delegate_cli.AgentRegistryTests.test_disabled_agent_cannot_resolve",
            "tests.test_delegate_cli.DelegateClientTests.test_disabled_agent_rejected_even_after_registration",
        ],
    },
    {
        "name": "C. 任务被拆词注入 argv（shell 注入风险）",
        "file": "app/delegate_cli.py",
        "old": '    argv.append(task)',
        "new": '    argv.extend(task.split())',
        "tests": [
            "tests.test_delegate_cli.DelegateClientTests.test_plan_injects_task_as_single_argv",
            "tests.test_delegate_cli.DelegateClientTests.test_task_with_shell_chars_is_single_argv_not_parsed",
        ],
    },
    {
        "name": "D. 工作目录白名单不再拦截（roots 空与越界两处同时改坏）",
        "file": "app/delegate_cli.py",
        "old": '    roots = [os.path.abspath(r) for r in (allowed_roots or []) if r]\n    if not roots:\n        raise DelegateError("未配置派单工作目录白名单，已拒绝执行")\n    real = os.path.realpath(work_dir)\n    for root in roots:\n        try:\n            if os.path.commonpath([real, os.path.realpath(root)]) == os.path.realpath(root):\n                return work_dir\n        except ValueError:\n            continue\n    raise DelegateError("Agent 工作目录不在白名单内")',
        "new": '    return work_dir  # MUTATION: 白名单整体失效',
        "tests": [
            "tests.test_delegate_cli.DelegateClientTests.test_work_dir_without_whitelist_rejected",
            "tests.test_delegate_cli.DelegateClientTests.test_work_dir_outside_whitelist_rejected",
        ],
    },
    {
        "name": "E. 篡改任务不被发现（确认后目标变化仍执行）",
        "file": "app/delegate_cli.py",
        "old": '        if argv != value.get("argv"):\n            raise DelegateError("派单命令已变化，已取消执行")',
        "new": '        if False:\n            raise DelegateError("changed")',
        "tests": [
            "tests.test_delegate_cli.DelegateClientTests.test_reexecute_rejects_tampered_task",
        ],
    },
    {
        "name": "F. 超时被冒充成功",
        "file": "app/delegate_cli.py",
        "old": '        if result.get("timed_out"):\n            return False, "验证未通过：派单超时已终止，未拿到完整回执。"',
        "new": '        if False:\n            return False, "timeout"',
        "tests": [
            "tests.test_delegate_cli.DelegateClientTests.test_timeout_reported_as_timeout_not_success",
        ],
    },
    {
        "name": "G. 非零退出码被冒充成功",
        "file": "app/delegate_cli.py",
        "old": '        if result.get("exit_code") != 0:\n            return False, f"验证未通过：Agent 退出码 {result.get(\'exit_code\')}，未成功完成。"',
        "new": '        if False:\n            return False, "exit code"',
        "tests": [
            "tests.test_delegate_cli.DelegateClientTests.test_failure_exit_code_never_claimed_success",
        ],
    },
    {
        "name": "H. 权限总开关默认被打开",
        "file": "app/capabilities.py",
        "old": '        allow_delegate_cli=bool(permissions.get("allow_delegate_cli", False)),',
        "new": '        allow_delegate_cli=bool(permissions.get("allow_delegate_cli", True)),',
        "tests": [
            "tests.test_capabilities.CapabilityRegistryTests.test_delegate_cli_denied_by_default_even_without_client",
        ],
    },
    {
        "name": "I. 设置页不保存派单开关",
        "file": "app/settings_panel.py",
        "old": '            "allow_delegate_cli": bool(self.allow_delegate_cli_check.isChecked()),',
        "new": '            "allow_delegate_cli": False,',
        "tests": [
            "tests.test_settings.SettingsPanelTests.test_delegate_cli_setting_roundtrip_and_reconfigure",
        ],
    },
    {
        "name": "J. 保存设置后不重新注入 client",
        "file": "app/settings_panel.py",
        "old": '        if self.delegate_reconfigure is not None:\n            self.delegate_reconfigure(cfg.load())',
        "new": '        pass  # MUTATION',
        "tests": [
            "tests.test_settings.SettingsPanelTests.test_delegate_cli_setting_roundtrip_and_reconfigure",
        ],
    },
]


def run_test(target):
    result = subprocess.run(
        [PY, "-m", "unittest", target], cwd=ROOT,
        capture_output=True, text=True, timeout=180,
    )
    return result.returncode, (result.stderr or result.stdout)[-1500:]


def main():
    failed = []
    for mutation in MUTATIONS:
        path = os.path.join(ROOT, mutation["file"])
        with open(path, "r", encoding="utf-8") as fh:
            original = fh.read()
        count = original.count(mutation["old"])
        if count != 1:
            failed.append((mutation["name"], f"变异点不唯一：{count} 处"))
            continue
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(original.replace(mutation["old"], mutation["new"], 1))
            for target in mutation["tests"]:
                code, output = run_test(target)
                if code == 0:
                    failed.append((mutation["name"], f"判据没变红：{target}"))
                    print(f"  [FAIL] {target}\n{output}")
                else:
                    print(f"  [RED OK] {target}")
        finally:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(original)
        code, output = run_test(mutation["tests"][0])
        if code != 0:
            failed.append((mutation["name"], "还原后判据仍红"))
            print(f"  [RESTORE FAIL]\n{output}")
        else:
            print(f"  [RESTORED GREEN] {mutation['name']}")

    print("\n=== 变异验证汇总 ===")
    if failed:
        for name, reason in failed:
            print(f"FAIL  {name}: {reason}")
        return 1
    print(f"PASS  {len(MUTATIONS)}/{len(MUTATIONS)} 轮改坏必红 + 还原必绿")
    return 0


if __name__ == "__main__":
    sys.exit(main())
