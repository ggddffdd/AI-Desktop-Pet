# -*- coding: utf-8 -*-
"""v1.0.35 小修关键分支：改坏必红 + 还原复绿。

- M1：done 活动状态不再启动回落定时器 → 绿环常亮
      → test_done_activity_returns_to_idle_after_hold 必须红
- M2：done 回落函数改成不动作 → 到点不回 idle
      → test_done_activity_returns_to_idle_after_hold 必须红
- M3：前台是小伴自己时不再回退到「最近外部前台窗口」 → 打字快捷键口令交回模型
      → test_own_window_foreground_uses_remembered_title 必须红
- M4：前台记忆不排除小伴自己的进程 → 记住的会是自己的对话窗
      → test_own_process_is_not_remembered 必须红

runner 纪律照抄 v134：MUTATIONS 规范结构、sys.executable、try/finally 字节级还原、
拒绝 rc=4/5（0 收集）、必须有测试结论输出、:: id。
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PY = sys.executable

PET_WINDOW = "app/pet_window.py"
LOCAL = "app/local_commands.py"

PET_TEST = "tests/test_pet_state.py"
LOCAL_TEST = "tests/test_local_instant_commands.py"

MUTATIONS = [
    {
        "id": "M1",
        "desc": "done 状态不启动回落定时器",
        "file": PET_WINDOW,
        "old": "            if value == \"done\":\n                self._activity_done_timer.start(pet_state.DONE_HOLD_MS)\n",
        "new": "            if value == \"done\":\n                pass  # MUTATION 不启动回落定时器\n",
        "tests": [f"{PET_TEST}::PetWindowActivityTests::test_done_activity_returns_to_idle_after_hold"],
    },
    {
        "id": "M2",
        "desc": "done 回落函数变成不动作",
        "file": PET_WINDOW,
        "old": "        if getattr(self, \"activity_state\", \"idle\") == \"done\":\n            self.activity_state = \"idle\"\n            self.update()\n",
        "new": "        if False:  # MUTATION 不回落 idle\n            self.activity_state = \"idle\"\n            self.update()\n",
        "tests": [f"{PET_TEST}::PetWindowActivityTests::test_done_activity_returns_to_idle_after_hold"],
    },
    {
        "id": "M3",
        "desc": "前台是小伴自己时不回退到最近外部窗口",
        "file": LOCAL,
        "old": "        if pid and int(pid) == os.getpid():\n            return remembered_foreground()\n",
        "new": "        if pid and int(pid) == os.getpid():\n            return \"\"  # MUTATION 不回退记忆窗口\n",
        "tests": [f"{LOCAL_TEST}::ResolveLocalActionTests::test_own_window_foreground_uses_remembered_title"],
    },
    {
        "id": "M4",
        "desc": "前台记忆不排除小伴自己的进程",
        "file": LOCAL,
        "old": "        if pid_value and pid_value == os.getpid():\n            return False\n",
        "new": "        if False:  # MUTATION 不排除自身进程\n            return False\n",
        "tests": [f"{LOCAL_TEST}::ResolveLocalActionTests::test_own_process_is_not_remembered"],
    },
]


def run_tests(test_ids):
    proc = subprocess.run(
        [PY, "-m", "pytest", *test_ids, "-q", "--no-header", "-p", "no:cacheprovider"],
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
