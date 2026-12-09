# -*- coding: utf-8 -*-
"""工单补录三/四/五（基线 3f21e7b）：改坏必红 + 还原复绿。

验证三条修复不是摆设：
- M1：把「按类所在模块取源码」改回 method.__code__.co_filename（补录三根因）
      → test_skip_check_uses_module_source_not_co_filename 必须红
- M2：去掉夹具 sections 非空断言，退回空转判据（补录四）
      → test_depth_sections_assertion_guards_against_vacuous_pass 必须红
- M3：去掉 v114 开局基线闸门（补录五）
      → test_v114_v118_have_baseline_gate 必须红
- M4：去掉 v118 开局基线闸门（补录五）
      → 同上判据必须红

runner 纪律照抄 v124：sys.executable、try/finally 字节级还原、
拒绝 rc=4/5（0 收集）、必须有测试结论输出、test id 用 :: 写法。
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PY = sys.executable

TOOL_RESIDUAL = "tests/test_tool_residual_p3.py"
DISK_V114 = "tests/test_disk_attribution_v114.py"

MUTATIONS = [
    {
        "id": "M1",
        "desc": "补录三：退回按 co_filename 反推源码（skip 包装后假红）",
        "file": TOOL_RESIDUAL,
        "old": ("    cls = getattr(mod, cls_name)\n"
                "    module = sys.modules[cls.__module__]\n"
                "    src = pathlib.Path(module.__file__).read_text(encoding=\"utf-8\")\n"),
        "new": ("    cls = getattr(mod, cls_name)\n"
                "    method = getattr(cls, meth_name)\n"
                "    src = pathlib.Path(method.__code__.co_filename).read_text(encoding=\"utf-8\")\n"
                "    module = sys.modules[cls.__module__]  # MUTATION\n"),
        "tests": [f"{TOOL_RESIDUAL}::SnapshotSkipTests::test_skip_check_uses_module_source_not_co_filename"],
    },
    {
        "id": "M2",
        "desc": "补录四：去掉夹具 sections 非空断言（退化成空转）",
        "file": DISK_V114,
        "old": ('            self.assertTrue(result["sections"],\n'
                '                            "夹具目录应至少产生一个分区段（空 sections = 断言空转，不算数）")\n'),
        "new": '            pass  # MUTATION：去掉空转防护\n',
        "tests": [f"{TOOL_RESIDUAL}::SnapshotSkipTests::test_depth_sections_assertion_guards_vacuous_pass"],
    },
    {
        "id": "M3",
        "desc": "补录五：去掉 v114 开局基线闸门",
        "file": "tools/mutation_check_v114.py",
        "old": '    baseline_rc, baseline_out = run_tests()\n',
        "new": '    baseline_rc, baseline_out = 0, ""  # MUTATION\n',
        "tests": [f"{TOOL_RESIDUAL}::BaselineGateTests::test_v114_v118_have_baseline_gate"],
    },
    {
        "id": "M4",
        "desc": "补录五：去掉 v118 开局基线闸门",
        "file": "tools/mutation_check_v118.py",
        "old": '    baseline_rc, baseline_out = run_tests()\n',
        "new": '    baseline_rc, baseline_out = 0, ""  # MUTATION\n',
        "tests": [f"{TOOL_RESIDUAL}::BaselineGateTests::test_v114_v118_have_baseline_gate"],
    },
]


def run_tests(test_ids):
    proc = subprocess.run(
        [PY, "-m", "pytest", *test_ids, "-q", "--no-header", "-p", "no:cacheprovider"],
        capture_output=True, text=True, timeout=900, cwd=str(ROOT),
    )
    if proc.returncode in (4, 5):
        raise RuntimeError("判据未收集到测试（rc=%d），不能算红：%s"
                           % (proc.returncode, (proc.stdout or "")[-600:]))
    out = proc.stdout or ""
    if "passed" not in out and "failed" not in out and "error" not in out:
        raise RuntimeError("判据输出无测试结论（rc=%d）：%s" % (proc.returncode, out[-600:]))
    return proc.returncode != 0, out[-1500:]


def main():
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
