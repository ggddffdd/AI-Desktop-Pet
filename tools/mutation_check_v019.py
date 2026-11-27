# -*- coding: utf-8 -*-
"""v0.19.0 变异验证：改坏 all_once 教学/批量可视化 → 判据必须变红 → 字节级还原。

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
        "name": "A. 批量执行前缀不再识别（免弹窗步骤全变单项）",
        "file": "app/batch_presentation.py",
        "old": '    if result.startswith(BATCH_RESULT_PREFIX):\n        return "all_once_batch" if scope == "all_once" else "batch"',
        "new": '    if False and result.startswith(BATCH_RESULT_PREFIX):\n        return "all_once_batch" if scope == "all_once" else "batch"',
        "tests": [
            "tests.test_batch_presentation.BatchSummaryTests.test_all_once_batch_marks_high_risk_steps",
            "tests.test_task_panel_batch.TaskPanelBatchTests.test_all_once_task_shows_batch_authorization_and_step_detail",
        ],
    },
    {
        "name": "B. all_once 批准范围不再生效（整条授权降级为普通批量）",
        "file": "app/batch_presentation.py",
        "old": '        return "all_once_batch" if scope == "all_once" else "batch"',
        "new": '        return "batch"',
        "tests": [
            "tests.test_batch_presentation.BatchSummaryTests.test_all_once_batch_marks_high_risk_steps",
            "tests.test_task_panel_batch.TaskPanelBatchTests.test_all_once_task_shows_batch_authorization_and_step_detail",
        ],
    },
    {
        "name": "C. 目标变化重确认不再识别",
        "file": "app/batch_presentation.py",
        "old": '    if any(marker in text for marker in RECHECK_MARKERS):',
        "new": '    if False and any(marker in text for marker in RECHECK_MARKERS):',
        "tests": [
            "tests.test_batch_presentation.BatchSummaryTests.test_target_change_marker_wins_over_batch_prefix",
        ],
    },
    {
        "name": "D. T3 计划外单步动作不再计入执行方式",
        "file": "app/batch_presentation.py",
        "old": '            extras.append(raw)',
        "new": '            pass  # MUTATION',
        "tests": [
            "tests.test_batch_presentation.BatchSummaryTests.test_t3_three_files_without_plan_show_three_individual",
            "tests.test_task_panel_batch.TaskPanelBatchTests.test_t3_three_files_without_plan_show_three_individual",
        ],
    },
    {
        "name": "E. 教学文案丢掉「怎么验证」一段",
        "file": "app/batch_presentation.py",
        "old": '    keys = ("title", "open", "use", "verify", "compare_low", "compare_all",',
        "new": '    keys = ("title", "open", "use", "compare_low", "compare_all",',
        "tests": [
            "tests.test_batch_presentation.AllOnceLessonTests.test_lesson_text_is_plain_and_complete",
            "tests.test_settings.SettingsPanelTests.test_all_once_lesson_is_visible_in_permissions_tab",
        ],
    },
    {
        "name": "F. 任务面板不显示执行方式列内容",
        "file": "app/task_panel.py",
        "old": '                view["label"],',
        "new": '                "",',
        "tests": [
            "tests.test_task_panel_batch.TaskPanelBatchTests.test_all_once_task_shows_batch_authorization_and_step_detail",
            "tests.test_task_panel_batch.TaskPanelBatchTests.test_t3_three_files_without_plan_show_three_individual",
        ],
    },
    {
        "name": "G. 设置页教学控件不接线",
        "file": "app/settings_panel.py",
        "old": '        self.all_once_lesson_label = QLabel(batch_presentation.lesson_text())',
        "new": '        self.all_once_lesson_label = QLabel("")',
        "tests": [
            "tests.test_settings.SettingsPanelTests.test_all_once_lesson_is_visible_in_permissions_tab",
        ],
    },
    {
        "name": "H. 进度条不再按批量/单项区分配色",
        "file": "app/task_panel.py",
        "old": '            color = batch_presentation.CHUNK_COLORS.get(\n                view["chunk"], batch_presentation.CHUNK_COLORS["none"]\n            )',
        "new": '            color = "#7BA7D7"',
        "tests": [
            "tests.test_task_panel_batch.TaskPanelBatchTests.test_all_once_task_shows_batch_authorization_and_step_detail",
            "tests.test_task_panel_batch.TaskPanelBatchTests.test_t3_three_files_without_plan_show_three_individual",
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
