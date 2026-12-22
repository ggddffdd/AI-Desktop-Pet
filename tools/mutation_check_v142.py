# -*- coding: utf-8 -*-
"""v1.0.42 P4 只读「指出/标出」关键分支：改坏必红 + 还原复绿。

- M1：parse_point 去掉疑问/否定/复合拒绝 → 「指出 点击 好吗」也被当控件名
      → test_rejects 必须红
- M2：match_by_name 不过滤不可见/禁用控件 → 隐藏控件被标出
      → test_match_by_name_filters_and_casefolds 必须红
- M3：面板不再发 point_requested → 本地只读路径空转
      → test_point_takes_local_readonly_path 必须红

runner 纪律照抄 v141。
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PY = sys.executable

LOCAL = "app/local_commands.py"
SNAP = "app/ui_snapshot.py"
CHAT = "app/chat_panel.py"
TEST = "tests/test_point_command.py"

MUTATIONS = [
    {
        "id": "M1",
        "desc": "指出口令不拒绝疑问/复合句",
        "file": LOCAL,
        "old": "    if any(pattern.search(name) for pattern in (_QUESTION, _RENAME, _EXTRA, _MULTI)):\n        return None\n    if _POINT_NEGATION.search(name):\n        return None\n    return name\n",
        "new": "    if False:  # MUTATION 不拒绝疑问/复合句\n        return None\n    if _POINT_NEGATION.search(name):\n        return None\n    return name\n",
        "tests": [f"{TEST}::ParsePointTests::test_rejects"],
    },
    {
        "id": "M2",
        "desc": "控件匹配不过滤不可见/禁用",
        "file": SNAP,
        "old": "        if not item.get(\"visible\") or not item.get(\"enabled\"):\n            continue\n",
        "new": "        if False:  # MUTATION 不过滤不可见/禁用\n            continue\n",
        "tests": [f"{TEST}::SnapshotTests::test_match_by_name_filters_and_casefolds"],
    },
    {
        "id": "M3",
        "desc": "面板不发 point_requested",
        "file": CHAT,
        "old": "            self.point_requested.emit(request_id, name)\n",
        "new": "            pass  # MUTATION 不发 point_requested\n",
        "tests": [f"{TEST}::PointFlowTests::test_point_takes_local_readonly_path"],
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
