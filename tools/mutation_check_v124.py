# -*- coding: utf-8 -*-
"""工具轮 · 变异验证：老变异脚本 test id 体检必须改坏必红。

M1 把「拼错类名报 NO_CLASS」的逻辑摘掉 → 类名失效判据必须红。
M2 把「拼错方法名报 NO_METHOD」的逻辑摘掉 → 方法名失效判据必须红。
M3 把 scan() 的名单来源写死成只扫第一个 → 「必须覆盖 21 脚本」判据必须红。
M4 把模块级函数校验去掉 → 合法/失效模块函数判据必须红。

还原一律写回原字节 + 核对，绝不用 git restore。解释器一律 sys.executable。
判据 id 用 :: 写法，拒绝 rc=4/5 空收集（不重蹈老脚本的覆辙）。
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
AUDIT = ROOT / "tools" / "audit_legacy_mutation_ids.py"
TESTS = "tests/test_legacy_mutation_ids.py"

MUTATIONS = [
    {
        "id": "M1",
        "file": AUDIT,
        "desc": "摘掉 NO_CLASS 校验（类名拼错不再报）",
        "old": (
            "                elif len(chain) == 2:\n"
            "                    if chain[0] not in classes:\n"
            "                        bad.append((name, tid, \"NO_CLASS\"))\n"
            "                    elif chain[1] not in classes[chain[0]]:\n"
            "                        bad.append((name, tid, \"NO_METHOD\"))\n"
        ),
        "new": (
            "                elif len(chain) == 2:\n"
            "                    if False:  # MUTATION\n"
            "                        bad.append((name, tid, \"NO_CLASS\"))\n"
            "                    elif chain[1] not in classes.get(chain[0], ()):\n"
            "                        bad.append((name, tid, \"NO_METHOD\"))\n"
        ),
        "tests": [
            f"{TESTS}::LegacyMutationIdTests::test_detects_broken_class_name",
        ],
    },
    {
        "id": "M2",
        "file": AUDIT,
        "desc": "摘掉 NO_METHOD 校验（方法拼错不再报）",
        "old": (
            "                    elif chain[1] not in classes[chain[0]]:\n"
            "                        bad.append((name, tid, \"NO_METHOD\"))\n"
        ),
        "new": (
            "                    elif False:  # MUTATION\n"
            "                        bad.append((name, tid, \"NO_METHOD\"))\n"
        ),
        "tests": [
            f"{TESTS}::LegacyMutationIdTests::test_detects_broken_method_name",
        ],
    },
    {
        "id": "M3",
        "file": AUDIT,
        "desc": "scan 名单写死成只扫第一个（静默漏扫 20 个脚本）",
        "old": '    names = list(names) if names is not None else list(LEGACY_SCRIPTS)\n',
        "new": '    names = list(names) if names is not None else list(LEGACY_SCRIPTS[:1])  # MUTATION\n',
        "tests": [
            f"{TESTS}::LegacyMutationIdTests::test_every_real_id_resolves",
        ],
    },
    {
        "id": "M4",
        "file": AUDIT,
        "desc": "模块级函数校验去掉（合法模块函数误报/失效不报）",
        "old": (
            "                if len(chain) == 1:\n"
            "                    if chain[0] not in funcs:\n"
            "                        bad.append((name, tid, \"NO_METHOD\"))\n"
        ),
        "new": (
            "                if len(chain) == 1:\n"
            "                    if False:  # MUTATION\n"
            "                        bad.append((name, tid, \"NO_METHOD\"))\n"
        ),
        "tests": [
            f"{TESTS}::LegacyMutationIdTests::test_detects_broken_module_function",
        ],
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
    originals = {m["file"]: m["file"].read_bytes() for m in MUTATIONS}
    results = []
    try:
        for m in MUTATIONS:
            path = m["file"]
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
