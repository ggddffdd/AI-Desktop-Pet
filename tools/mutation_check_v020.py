# -*- coding: utf-8 -*-
"""v0.20.0 变异验证：改坏后台队列真链路 → 判据必须变红 → 字节级还原。

铁律：绝不用 git restore；每轮按字节替换并在 finally 还原原文。
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _mutation_locate import resolve_mutation_path  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

MUTATIONS = [
    {
        "name": "A. 扁平配置归一化失效（定时续跑开关被吞）",
        "file": "app/task_scheduler.py",
        "old": "    if not isinstance(section, dict) and any(key in raw for key in DEFAULTS):",
        "new": "    if False:",
        "tests": [
            "tests.test_task_scheduler.TaskSchedulerTests.test_resume_mode_reaches_ui_when_all_gates_pass",
        ],
    },
    {
        "name": "B. 定时续跑开关不再拦截（安全闸门失效）",
        "file": "app/task_scheduler.py",
        "old": '    if not cfg["allow_resume"]:',
        "new": '    if False:',
        "tests": [
            "tests.test_task_scheduler.TaskSchedulerTests.test_resume_mode_degrades_in_event_when_switch_is_off",
            "tests.test_task_panel_scheduled.TaskPanelScheduledTests.test_panel_shows_downgrade_reason_not_silent_auto_run",
        ],
    },
    {
        "name": "C. once 槽位不再绑定计划时间（重启后重复触发）",
        "file": "app/task_scheduler.py",
        "old": '        return f"once:{int(due)}", due, due',
        "new": '        return "once:fixed", due, due',
        "tests": [
            "tests.test_task_scheduler.TaskSchedulerTests.test_due_emits_once_and_survives_restart",
        ],
    },
    {
        "name": "D. due 不再按已触发槽位去重",
        "file": "app/task_scheduler.py",
        "old": '            if task["last_fired_slot"] == slot:\n                continue',
        "new": '            if False and task["last_fired_slot"] == slot:\n                continue',
        "tests": [
            "tests.test_task_scheduler.TaskSchedulerTests.test_fired_slot_deduplicates_even_when_task_stays_active",
            "tests.test_scheduled_store.ScheduledStoreTests.test_interval_task_fires_once_per_slot_even_after_restart",
        ],
    },
    {
        "name": "E. 错过任务被静默补跑（重复副作用风险）",
        "file": "app/task_scheduler.py",
        "old": '                if self.config["missed_policy"] == "skip":',
        "new": '                if False:',
        "tests": [
            "tests.test_task_scheduler.TaskSchedulerTests.test_missed_run_is_skipped_not_replayed_by_default",
        ],
    },
    {
        "name": "F. mark_fired 幂等判定被去掉",
        "file": "app/task_scheduler.py",
        "old": '        if task["last_fired_slot"] == slot:\n            return False',
        "new": '        if False and task["last_fired_slot"] == slot:\n            return False',
        "tests": [
            "tests.test_task_scheduler.TaskSchedulerTests.test_due_emits_once_and_survives_restart",
        ],
    },
    {
        "name": "G. 面板隐藏续跑降级原因",
        "file": "app/task_scheduler.py",
        "old": '            return "只提醒（已降级）", reason',
        "new": '            return "只提醒", ""',
        "tests": [
            "tests.test_task_panel_scheduled.TaskPanelScheduledTests.test_panel_shows_downgrade_reason_not_silent_auto_run",
        ],
    },
    {
        "name": "H. 设置页不保存续跑开关",
        "file": "app/settings_panel.py",
        "old": '            "allow_resume": bool(self.background_resume_check.isChecked()),',
        "new": '            "allow_resume": False,',
        "tests": [
            "tests.test_settings.SettingsPanelTests.test_background_queue_settings_roundtrip_and_apply",
        ],
    },
    {
        "name": "I. 面板不再声明「不自动放行副作用」",
        "file": "app/task_panel.py",
        "old": 'f"共 {len(rows)} 条定时任务；到点只提醒，不自动放行副作用。"',
        "new": 'f"共 {len(rows)} 条定时任务。"',
        "tests": [
            "tests.test_task_panel_scheduled.TaskPanelScheduledTests.test_panel_lists_real_queue_and_shows_never_execute_wording",
        ],
    },
    {
        "name": "J. 「立即开始」不再送目标进对话",
        "file": "app/task_panel.py",
        "old": '        self.scheduled_start_requested.emit(goal, int(task.get("task_id", 0) or 0))',
        "new": '        pass  # MUTATION',
        "tests": [
            "tests.test_task_panel_scheduled.TaskPanelScheduledTests.test_pause_resume_and_start_emit_real_signal",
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
        path = resolve_mutation_path(ROOT, mutation["file"], mutation["old"])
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
