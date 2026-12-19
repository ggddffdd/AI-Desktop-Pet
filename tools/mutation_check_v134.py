# -*- coding: utf-8 -*-
"""v1.0.34 优化（S1–S5）关键分支：改坏必红 + 还原复绿。

- M1：去掉「本地快捷键类即时命令要权限开关」的预检 → 权限关闭时不再交回模型
      → test_permission_off_falls_back_to_model 必须红
- M2：本地直通开关 local_instant_commands 写死 False → 下一页不再本地命中
      → test_page_hotkey_takes_local_path 必须红
- M3：分段计时差值反号 → 各阶段耗时变负
      → test_full_stage_record_and_append 必须红
- M4：采样网格对比判据恒 False → 小区域变化检不出
      → test_text_sized_small_change_is_detected 必须红
- M5：活动状态优先级里 error 落回 idle
      → test_priority_order 必须红
- M6：瞄准环去掉 WindowTransparentForInput → 不再是鼠标穿透
      → test_window_flags_make_it_click_through_and_non_focus 必须红
- M7：决策器把非 yes/no 也当合法答案
      → test_unexpected_answer_value_is_unknown 必须红
- M8：决策器超时后继续解析（不回 unknown）
      → test_timeout_is_unknown 必须红

runner 纪律照抄 v129：MUTATIONS 规范结构、sys.executable、try/finally 字节级还原、
拒绝 rc=4/5（0 收集）、必须有测试结论输出、:: id。
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PY = sys.executable

LOCAL = "app/local_commands.py"
CHAT = "app/chat_panel.py"
TIMING = "app/timing.py"
FRAME = "app/frame_stability.py"
PET_STATE = "app/pet_state.py"
OVERLAY = "app/point_overlay.py"
DECIDE = "app/decide.py"

FLOW = "tests/test_local_action_flow.py"
TIMING_T = "tests/test_timing.py"
GRID_T = "tests/test_frame_grid.py"
PET_T = "tests/test_pet_state.py"
DECIDE_T = "tests/test_decide.py"

MUTATIONS = [
    {
        "id": "M1",
        "desc": "去掉快捷键即时命令的权限预检",
        "file": LOCAL,
        "old": '    if not bool(getattr(policy, "allow_send_hotkey", False)):\n        return False\n',
        "new": '    if False:  # MUTATION 去掉权限预检\n        return False\n',
        "tests": [f"{FLOW}::LocalInstantFlowTests::test_permission_off_falls_back_to_model"],
    },
    {
        "id": "M2",
        "desc": "本地即时命令开关写死关闭",
        "file": CHAT,
        "old": '        allow_instant = bool(system_cfg.get("local_instant_commands", True))\n',
        "new": '        allow_instant = False  # MUTATION 开关写死关闭\n',
        "tests": [f"{FLOW}::LocalInstantFlowTests::test_page_hotkey_takes_local_path"],
    },
    {
        "id": "M3",
        "desc": "计时阶段差值反号",
        "file": TIMING,
        "old": "            return int(b) - int(a)\n",
        "new": "            return int(a) - int(b)  # MUTATION 差值反号\n",
        "tests": [f"{TIMING_T}::TimingCoreTests::test_full_stage_record_and_append"],
    },
    {
        "id": "M4",
        "desc": "网格变化判据恒 False",
        "file": FRAME,
        "old": "        if diff > threshold or -diff > threshold:\n",
        "new": "        if False:  # MUTATION 永不判变化\n",
        "tests": [f"{GRID_T}::LumaGridTests::test_text_sized_small_change_is_detected"],
    },
    {
        "id": "M5",
        "desc": "活动状态 error 落回 idle",
        "file": PET_STATE,
        "old": '    if ev.get("error"):\n        return "error"\n',
        "new": '    if ev.get("error"):\n        return "idle"  # MUTATION\n',
        "tests": [f"{PET_T}::ActivityStateTests::test_priority_order"],
    },
    {
        "id": "M6",
        "desc": "瞄准环去掉鼠标穿透窗口属性",
        "file": OVERLAY,
        "old": "            | Qt.WindowType.WindowTransparentForInput\n",
        "new": "            # MUTATION 去掉 WindowTransparentForInput\n",
        "tests": [f"{PET_T}::PointOverlayTests::test_window_flags_make_it_click_through_and_non_focus"],
    },
    {
        "id": "M7",
        "desc": "决策器接受非 yes/no 答案",
        "file": DECIDE,
        "old": '    if answer not in ("yes", "no"):\n        return _unknown("决策未给出可用的 yes/no")\n',
        "new": '    if False:  # MUTATION 不校验答案枚举\n        return _unknown("决策未给出可用的 yes/no")\n',
        "tests": [f"{DECIDE_T}::DecideTests::test_unexpected_answer_value_is_unknown"],
    },
    {
        "id": "M8",
        "desc": "决策器超时后不返回 unknown",
        "file": DECIDE,
        "old": '    if thread.is_alive():\n        return _unknown("决策超时")\n',
        "new": '    if False:  # MUTATION 去掉硬超时\n        return _unknown("决策超时")\n',
        "tests": [f"{DECIDE_T}::DecideTests::test_timeout_is_unknown"],
    },
]


def run_tests(test_ids):
    proc = subprocess.run(
        [PY, "-m", "pytest", *test_ids, "-q", "--no-header", "-p", "no:cacheprovider"],
        # 钉死 UTF-8 + 容错解码，避免中文 Windows 下 reader 线程按 GBK 解码炸掉。
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=900, cwd=str(ROOT),
    )
    if proc.returncode in (4, 5):
        raise RuntimeError("判据未收集到测试（rc=%d），不能算红：%s"
                           % (proc.returncode, (proc.stdout or "")[-600:]))
    out = proc.stdout or ""
    if "passed" not in out and "failed" not in out and "error" not in out:
        raise RuntimeError("判据输出无测试结论（rc=%d）：%s" % (proc.returncode, out[-600:]))
    return proc.returncode != 0, out[-1500:]


def _baseline_targets():
    files = []
    for mut in MUTATIONS:
        for test_id in mut["tests"]:
            head = test_id.split("::")[0]
            if head not in files:
                files.append(head)
    return files


def main():
    baseline_targets = _baseline_targets()
    try:
        baseline_red, baseline_tail = run_tests(baseline_targets)
    except RuntimeError as exc:
        print("基线不绿，变异无意义，先修判据（判据没跑起来：%s）" % exc)
        return 2
    baseline_rc = 1 if baseline_red else 0
    print("基线 %s returncode=%d（应为 0）" % (baseline_targets, baseline_rc))
    if baseline_rc != 0:
        print("基线不绿，变异无意义，先修判据")
        print(baseline_tail[-1500:])
        return 2

    originals = {(ROOT / m["file"]): (ROOT / m["file"]).read_bytes() for m in MUTATIONS}
    results = []
    try:
        for m in MUTATIONS:
            path = ROOT / m["file"]
            src = path.read_text(encoding="utf-8")
            n = src.count(m["old"])
            assert n == 1, "%s 锚命中 %d 次（必须恰为 1）" % (m["id"], n)
            path.write_text(src.replace(m["old"], m["new"], 1), encoding="utf-8")

            red, tail = run_tests(m["tests"])
            results.append((m["id"], m["desc"], red))
            print("%s %s %s" % ("RED  OK" if red else "MISS!!", m["id"], m["desc"]))
            if not red:
                print("  判据没变红：", tail[-600:])

            path.write_bytes(originals[path])
            assert path.read_bytes() == originals[path], "%s 还原不干净" % m["id"]
    finally:
        for path, data in originals.items():
            path.write_bytes(data)

    all_ids = [t for m in MUTATIONS for t in m["tests"]]
    green, tail = run_tests(all_ids)
    print("=" * 60)
    print("还原后全绿:", "OK" if not green else "FAIL\n" + tail[-800:])
    killed = sum(1 for _, _, red in results if red)
    print("变异全红: %d/%d" % (killed, len(results)))
    return 0 if killed == len(results) and not green else 1


if __name__ == "__main__":
    sys.exit(main())
