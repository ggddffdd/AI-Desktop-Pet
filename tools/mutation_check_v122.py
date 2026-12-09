"""v1.0.20 之后的工具轮 · 变异验证：P2「变异脚本崩溃留下坏源码」的判据必须改坏必红。

M1 把 v114 的 PY 改回写死绝对路径 → 「禁止写死解释器」必须红。
M2 去掉 v114 的 finally 还原（改成普通写回）→ 「注入必须有 finally 还原」必须红。
M3 把打包闸门的 watch 路径从 app/main.py 换成不存在的目录 →
   「打包闸门必须拦脏源码」必须红（闸门形同虚设）。
M4 把 build.ps1 里闸门的 throw 改成 Write-Warning（只警告不中止）→
   「闸门失败必须中止打包」必须红。

还原一律写回原字节 + 核对，绝不用 git restore。
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
V114 = ROOT / "tools" / "mutation_check_v114.py"
GATE = ROOT / "tools" / "check_clean_source.py"
BUILD = ROOT / "build.ps1"
TESTS = "tests.test_mutation_script_safety"

MUTATIONS = [
    {
        "id": "M1",
        "file": V114,
        "desc": "解释器路径改回写死的 C:\\Users\\xyb\\...",
        "old": "PY = sys.executable  # 绝不写死某台机器的路径：换机器/沙箱里找不到解释器会崩在变异注入后\n",
        "new": 'PY = r"C:\\Users\\xyb\\AppData\\Local\\Programs\\Python\\Python312\\python.exe"  # MUTATION\n',
        "tests": [f"{TESTS}.MutationScriptDisciplineTests.test_no_hardcoded_python_path"],
    },
    {
        "id": "M2",
        "file": V114,
        "desc": "finally 还原改成普通写回（崩在 run_tests 就留下坏源码）",
        "old": (
            "        finally:\n"
            "            path.write_text(original, encoding=\"utf-8\")\n"
            "            restored = path.read_text(encoding=\"utf-8\")\n"
        ),
        "new": (
            "        if True:  # MUTATION: finally 还原被摘掉\n"
            "            path.write_text(original, encoding=\"utf-8\")\n"
            "            restored = path.read_text(encoding=\"utf-8\")\n"
        ),
        "tests": [
            f"{TESTS}.MutationScriptDisciplineTests.test_every_self_writing_script_has_restore_guard",
        ],
    },
    {
        "id": "M3",
        "file": GATE,
        "desc": "闸门只盯不存在的目录（app 有改动也放行）",
        "old": 'WATCHED = ("app", "main.py")\n',
        "new": 'WATCHED = ("no_such_dir_for_mutation",)  # MUTATION\n',
        "tests": [
            f"{TESTS}.MutationScriptDisciplineTests.test_pack_gate_blocks_dirty_source",
        ],
    },
    {
        "id": "M4",
        "file": BUILD,
        "desc": "闸门失败只警告不中止",
        "old": '    throw "干净源码闸门未通过（退出码 $LASTEXITCODE），打包中止。请确认源码已提交干净；确需放行个别文件用 AI_DESKTOP_PET_ALLOW_DIRTY=app/xxx.py。"\n',
        "new": '    Write-Warning "MUTATION: 闸门失败但只警告"\n',
        "tests": [
            f"{TESTS}.MutationScriptDisciplineTests.test_build_script_calls_gate",
        ],
    },
]


def run_tests(test_ids):
    proc = subprocess.run(
        [PY, "-m", "pytest", *test_ids, "-q", "--no-header", "-p", "no:cacheprovider"],
        capture_output=True, text=True, timeout=900, cwd=str(ROOT),
    )
    return proc.returncode != 0, proc.stdout[-1500:]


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
    print(f"\n还原后全绿: {green}")
    if not green:
        print(tail[-1200:])

    missed = [r for r in results if not r[2]]
    print(f"\n变异 {len(results) - len(missed)}/{len(results)} 全红")
    return 1 if (missed or not green) else 0


if __name__ == "__main__":
    sys.exit(main())
