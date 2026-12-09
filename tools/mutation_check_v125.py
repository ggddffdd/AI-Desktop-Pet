# -*- coding: utf-8 -*-
"""工具层残留两条（工单 2026-12-09）变异验证：改坏必红 + 还原复绿。

M1/M2：4 条快照测试的跳过条件——改成无条件 skip / 条件反转，判据必须红。
M3/M4：psutil 导入——回捆进 win32 try 块 / 去掉 None 兜底，判据必须红。

纪律：
- test id 用 :: 写法，runner 拒绝 rc∈(4,5) 与「无测试结论输出」（防假红）。
- 注入与还原全包 try/finally；还原直接写回原文 + 字节级核对；绝不用 git restore。
- PY = sys.executable，绝不写死路径。
"""
import ast
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PY = sys.executable
TESTS = ["tests/test_tool_residual_p3.py"]

MUTATIONS = [
    {
        "id": "M1",
        "desc": "把条件跳过改成无条件 skip（Windows 上也不跑 = 用跳过换绿灯）",
        "file": "tests/test_perf_v118.py",
        "old": ('    @unittest.skipUnless(proc_snapshot.available(),\n'
                '                         "原生快照仅 64 位 Windows 可用")\n'
                '    def test_snapshot_returns_real_processes(self):\n'),
        "new": ('    @unittest.skip("MUTATION 无条件跳过")\n'
                '    def test_snapshot_returns_real_processes(self):\n'),
    },
    {
        "id": "M2",
        "desc": "跳过条件反转：快照可用反而跳过、不可用反而真跑",
        "file": "tests/test_perf_v118.py",
        "old": ('    @unittest.skipUnless(proc_snapshot.available(),\n'
                '                         "原生快照仅 64 位 Windows 可用")\n'
                '    def test_snapshot_returns_real_processes(self):\n'),
        "new": ('    @unittest.skipIf(proc_snapshot.available(),\n'
                '                     "MUTATION 条件反转")\n'
                '    def test_snapshot_returns_real_processes(self):\n'),
    },
    {
        "id": "M3",
        "desc": "删掉 psutil 独立导入块（名字不再绑定，非 Windows 判据 AttributeError）",
        "file": "app/environment.py",
        "old": ('# 这里单独导入并保证名字一定绑定（装不上置 None），_WIN 语义不变。\n'
                'try:\n'
                '    import psutil\n'
                'except ImportError:\n'
                '    psutil = None\n'),
        "new": '',
    },
    {
        "id": "M4",
        "desc": "psutil 导入失败不留 None 兜底（非 Windows 变 NameError）",
        "file": "app/environment.py",
        "old": ('try:\n'
                '    import psutil\n'
                'except ImportError:\n'
                '    psutil = None\n'),
        "new": ('try:\n'
                '    import psutil\n'
                'except ImportError:\n'
                '    pass  # MUTATION 不兜底\n'),
    },
]


def run_tests():
    proc = subprocess.run(
        [PY, "-m", "pytest", *TESTS, "-q", "--no-header", "-x"],
        cwd=ROOT, capture_output=True, text=True, timeout=900,
    )
    out = proc.stdout + proc.stderr
    # 拒绝空收集 / 用法错误造成的假红：rc 4/5 或输出没有测试结论。
    if proc.returncode in (4, 5) or ("passed" not in out and "failed" not in out
                                     and "skipped" not in out and "error" not in out):
        return 0, out + "\n[RUNNER] 空收集/用法错误，判为不可信红"
    return proc.returncode, out


def syntax_ok(path):
    try:
        ast.parse(path.read_text(encoding="utf-8"))
        return True
    except SyntaxError:
        return False


def main():
    results = []
    for mut in MUTATIONS:
        path = ROOT / mut["file"]
        original = path.read_text(encoding="utf-8")
        hits = original.count(mut["old"])
        if hits != 1:
            print(f"[{mut['id']}] 锚命中 {hits} 次（必须恰为 1）→ 跳过")
            results.append((mut["id"], "ANCHOR_ERROR", hits))
            continue
        try:
            path.write_text(original.replace(mut["old"], mut["new"], 1), encoding="utf-8")
            if not syntax_ok(path):
                print(f"[{mut['id']}] 变异后语法坏 → 记为脚本缺陷")
                results.append((mut["id"], "SYNTAX_ERROR", 0))
                continue
            code, out = run_tests()
            killed = code != 0
            print(f"[{mut['id']}] {'红(抓住)' if killed else '绿(漏网!)'} — {mut['desc']}")
            if not killed:
                print(out[-1500:])
            results.append((mut["id"], "KILLED" if killed else "SURVIVED", 0))
        finally:
            path.write_text(original, encoding="utf-8")
            restored = path.read_text(encoding="utf-8")
            if restored != original or not syntax_ok(path):
                path.write_text(original, encoding="utf-8")
                print(f"[{mut['id']}] 还原异常，已按原文覆写")

    code, out = run_tests()
    print(f"\n还原后全绿校验: {'PASS' if code == 0 else 'FAIL'}")
    if code != 0:
        print(out[-3000:])

    for rel in ("tests/test_perf_v118.py", "app/environment.py"):
        p = ROOT / rel
        print(f"语法检查 {p.name}: {'OK' if syntax_ok(p) else 'BROKEN'}")

    print("\n=== 汇总 ===")
    for mid, status, hits in results:
        print(f"  {mid}: {status}" + (f" (命中 {hits})" if status == "ANCHOR_ERROR" else ""))
    bad = [r for r in results if r[1] != "KILLED"]
    print(f"\n变异 {len(results) - len(bad)}/{len(results)} 精准全红")
    return 1 if (bad or code != 0) else 0


if __name__ == "__main__":
    sys.exit(main())
