# -*- coding: utf-8 -*-
"""v1.0.43 P1 控件编号关键分支：改坏必红 + 还原复绿。

- M1：编号过滤不过滤不可见/禁用控件 → 隐藏控件也被编号
      → test_filters_and_numbers 必须红
- M2：编号表不看 20 秒过期 → 过期仍可点
      → test_table_valid_and_resolve 必须红
- M3：面板不发 ui_numbers_requested → 编号路径空转
      → test_show_numbers_takes_local_readonly_path 必须红
- M4：点击编号不限制 1–48 上限
      → test_rejects 必须红

runner 纪律照抄 v142。
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PY = sys.executable

NUM = "app/ui_numbers.py"
CHAT = "app/chat_panel.py"
TEST = "tests/test_ui_numbers.py"

MUTATIONS = [
    {
        "id": "M1",
        "desc": "编号不过滤不可见/禁用控件",
        "file": NUM,
        "old": "        if not control.get(\"visible\") or not control.get(\"enabled\"):\n            continue\n",
        "new": "        if False:  # MUTATION 不过滤可见/可用\n            continue\n",
        "tests": [f"{TEST}::NumberControlsTests::test_filters_and_numbers"],
    },
    {
        "id": "M2",
        "desc": "编号表忽略过期时间",
        "file": NUM,
        "old": "        return (float(now) - created) * 1000.0 <= float(ttl_ms)\n",
        "new": "        return True  # MUTATION 忽略过期\n",
        "tests": [f"{TEST}::NumberControlsTests::test_table_valid_and_resolve"],
    },
    {
        "id": "M3",
        "desc": "面板不发 ui_numbers_requested",
        "file": CHAT,
        "old": "            self.ui_numbers_requested.emit(request_id, kind, \"\" if arg is None else str(arg))\n",
        "new": "            pass  # MUTATION 不发 ui_numbers_requested\n",
        "tests": [f"{TEST}::NumbersFlowTests::test_show_numbers_takes_local_readonly_path"],
    },
    {
        "id": "M4",
        "desc": "点击编号不限制 1-48 上限",
        "file": NUM,
        "old": "        if 1 <= number <= MAX_NUMBERS:\n            return (\"click\", number)\n",
        "new": "        if number >= 1:  # MUTATION 不限制上限\n            return (\"click\", number)\n",
        "tests": [f"{TEST}::ParseNumbersCommandTests::test_rejects"],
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


def main():
    targets = [TEST]
    try:
        baseline_red, baseline_tail = run_tests(targets)
    except RuntimeError as exc:
        print("基线不绿，变异无意义，先修判据（判据没跑起来：%s）" % exc)
        return 2
    print("基线 %s returncode=%d（应为 0）" % (targets, 1 if baseline_red else 0))
    if baseline_red:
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
