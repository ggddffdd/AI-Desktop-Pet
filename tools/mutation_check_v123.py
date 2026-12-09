"""v1.0.21 · 变异验证：P3 三条判据必须改坏必红。

M1 把 _basename_any 改回 os.path.basename（Linux 上不切反斜杠）
   → 跨平台剥路径判据必须红。
M2 把 suggest_candidates 的 add() 改回直接调 os.path.basename（绕过新函数）
   → 「add 真走 _basename_any」判据必须红。
M3 把 _log_swallowed 的标签改成写死字符串（退回旧行为）
   → 「日志标签动态行号」判据必须红。
M4 把 proc_snapshot 的 wintypes 守卫去掉（退回 import 即炸）
   → 「非 Windows 可移植」判据必须红。

还原一律写回原字节 + 核对，绝不用 git restore。解释器一律 sys.executable。
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
CATALOG = ROOT / "app" / "app_catalog.py"
MAIN = ROOT / "main.py"
SNAP = ROOT / "app" / "proc_snapshot.py"
TESTS = "tests/test_portability_p3.py"

MUTATIONS = [
    {
        "id": "M1",
        "file": CATALOG,
        "desc": "_basename_any 改回 os.path.basename（平台相关）",
        "old": '    return re.split(r"[\\\\/]", text)[-1]\n',
        "new": '    return os.path.basename(text)  # MUTATION\n',
        "tests": [
            f"{TESTS}::BasenameAnyTests::test_basename_any_never_calls_os_path",
        ],
    },
    {
        "id": "M2",
        "file": CATALOG,
        "desc": "add() 绕过 _basename_any 直接用 os.path.basename",
        "old": '        text = _basename_any(_strip_exe(value).strip())\n',
        "new": '        text = os.path.basename(_strip_exe(value).strip())  # MUTATION\n',
        "tests": [
            f"{TESTS}::BasenameAnyTests::test_suggest_candidates_uses_portable_basename",
        ],
    },
    {
        "id": "M3",
        "file": MAIN,
        "desc": "_log_swallowed 标签退回写死字符串",
        "old": '            label = "%s:%d %s" % (name, line, where)\n',
        "new": '            label = "main.py:228 %s" % where  # MUTATION\n',
        "tests": [
            f"{TESTS}::SwallowLabelTests::test_log_label_carries_real_caller_line",
        ],
    },
    {
        "id": "M4",
        "file": SNAP,
        "desc": "wintypes 守卫去掉（import 阶段即炸）",
        "old": (
            "try:\n"
            "    from ctypes import wintypes\n"
            "except (ImportError, AttributeError):\n"
            "    # 非 Windows 没有 wintypes。本模块的契约是「不可用返回 None、绝不抛」，\n"
            "    # 导入阶段就不能炸——让 _build() 在缺 wintypes 时安静放弃走回退路径。\n"
            "    wintypes = None\n"
        ),
        "new": 'from ctypes import wintypes  # MUTATION\n',
        "tests": [
            f"{TESTS}::NonWindowsPortabilityTests::test_no_wintypes_imports_and_degrades",
        ],
    },
]


def run_tests(test_ids):
    proc = subprocess.run(
        [PY, "-m", "pytest", *test_ids, "-q", "--no-header", "-p", "no:cacheprovider"],
        capture_output=True, text=True, timeout=900, cwd=str(ROOT),
    )
    # pytest 返回码 4(用法错)/5(0 收集) 不是「判据抓住变异」，是判据没跑——
    # 历史脚本把任何非 0 都当红，dotted test id 曾造成 0 收集的假红。这里堵死。
    if proc.returncode in (4, 5):
        raise RuntimeError("判据未收集到测试（rc=%d），不能算红：%s"
                           % (proc.returncode, (proc.stdout or "")[-600:]))
    # 必须有「N passed」或「failed/error」之一，避免静默空跑
    out = proc.stdout or ""
    if "passed" not in out and "failed" not in out and "error" not in out:
        raise RuntimeError("判据输出无测试结论（rc=%d）：%s" % (proc.returncode, out[-600:]))
    return proc.returncode != 0, out[-1500:]


def main():
    originals = {m["file"]: m["file"].read_bytes() for m in MUTATIONS}
    results = []
    try:
        for m in MUTATIONS:
            path = m["file"]
            src = path.read_text(encoding="utf-8")
            n = src.count(m["old"])
            assert n == 1, f"{m['id']} 锚命中 {n} 次（必须恰为 1）"
            path.write_text(src.replace(m["old"], m["new"], 1), encoding="utf-8")

            red, tail = run_tests(m["tests"])
            results.append((m["id"], m["desc"], red))
            print(f"{'RED  OK' if red else 'MISS!!'} {m['id']} {m['desc']}")
            if not red:
                print("  判据没变红：", tail[-600:])

            path.write_bytes(originals[path])
            assert path.read_bytes() == originals[path], f"{m['id']} 还原不干净"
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
