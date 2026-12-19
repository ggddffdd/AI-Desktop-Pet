# -*- coding: utf-8 -*-
"""v1.0.41 多屏混合 DPI 映射：改坏必红 + 还原复绿。

- M1：_map_on_monitor 忽略显示器物理/逻辑起点偏移（仍全局 x/dpr）
      → test_map_on_monitor_handles_mixed_dpi 必须红

runner 纪律照抄 v140。
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PY = sys.executable

OVERLAY = "app/point_overlay.py"
TEST = "tests/test_pet_state.py"

MUTATIONS = [
    {
        "id": "M1",
        "desc": "多屏映射忽略显示器起点偏移",
        "file": OVERLAY,
        "old": "    lx = sleft + int(round((x - mleft) / dpr))\n    ly = stop + int(round((y - mtop) / dpr))\n",
        "new": "    lx = int(round(x / dpr))  # MUTATION 忽略 monitor/screen 偏移\n    ly = int(round(y / dpr))\n",
        "tests": [f"{TEST}::PointOverlayTests::test_map_on_monitor_handles_mixed_dpi"],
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
    targets = ["tests/test_pet_state.py"]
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
