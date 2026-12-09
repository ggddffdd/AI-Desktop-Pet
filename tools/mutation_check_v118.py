# -*- coding: utf-8 -*-
"""v1.0.18 变异验证：体检提速（原生进程快照）改坏必红 + 还原复绿。

纪律（踩过的坑）：
- 锚必须带行首缩进，且 assert 命中次数恰为 1（2 次命中比 0 次更危险）。
- 锚必须覆盖完整语句，否则变异自己语法错、不算数。
- 还原一律**直接写回原文 + 字节级核对**，不用「反向 replace」推期望值。
- 绝不用 git restore（会冲掉未提交改动）。
- 跑完必须查源文件语法。
"""
import ast
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PY = sys.executable  # 绝不写死某台机器的路径：换机器/沙箱里找不到解释器会崩在变异注入后
TESTS = ["tests/test_perf_v118.py"]

MUTATIONS = [
    {
        "id": "M1",
        "desc": "CPU% 公式漏除采样间隔（数值随 interval 爆炸）",
        "file": "app/environment.py",
        "old": '        out[pid] = (name, delta / 1e7 / interval * 100.0)\n',
        "new": '        out[pid] = (name, delta / 1e7 * 100.0)  # MUTATION\n',
    },
    {
        "id": "M2",
        "desc": "不再排除空闲进程与空名条目（把 System Idle 算进负载）",
        "file": "app/environment.py",
        "old": ('        if not name or name.lower() in ("system idle process", "idle"):\n'
                '            continue\n'),
        "new": ('        if False:  # MUTATION\n'
                '            continue\n'),
    },
    {
        "id": "M3",
        "desc": "窗口内新建进程没有基线也照样计入（凭空猜占用）",
        "file": "app/environment.py",
        "old": ('        before = first.get(pid)\n'
                '        if not before:\n'
                '            continue  # 采样窗口内新建的进程：没有基线，不猜\n'),
        "new": '        before = first.get(pid) or {"user": 0, "kernel": 0}  # MUTATION\n',
    },
    {
        "id": "M4",
        "desc": "第二次快照失败不降级（拿空结果硬算，等于谎报没有负载）",
        "file": "app/environment.py",
        "old": ('        second = proc_snapshot.snapshot()\n'
                '        if not second:\n'
                '            return None\n'),
        "new": '        second = proc_snapshot.snapshot() or {}  # MUTATION\n',
    },
    {
        "id": "M5",
        "desc": "快照异常不再降级而是往外抛（会拖垮体检）",
        "file": "app/proc_snapshot.py",
        "old": ('        return out\n'
                '    except Exception:\n'
                '        return None\n'),
        "new": ('        return out\n'
                '    except Exception:\n'
                '        raise  # MUTATION\n'),
    },
    {
        "id": "M6",
        "desc": "快速路径结果不排序（Top N 变成随机 N 个）",
        "file": "app/environment.py",
        "old": ('        if fast is not None:\n'
                '            scored = [(name, round(cpu, 1)) for name, cpu in fast.values() if cpu > 0]\n'
                '            scored.sort(key=lambda x: x[1], reverse=True)\n'
                '            return scored[:n]\n'),
        "new": ('        if fast is not None:\n'
                '            scored = [(name, round(cpu, 1)) for name, cpu in fast.values() if cpu > 0]\n'
                '            return scored[:n]  # MUTATION：不排序\n'),
    },
    {
        "id": "M7",
        "desc": "放弃 64 位判断（32 位上按错误偏移读结构体）",
        "file": "app/proc_snapshot.py",
        "old": ('    if wintypes is None or not _IS_64BIT:\n'
                '        return False\n'),
        "new": ('    if False:  # MUTATION\n'
                '        return False\n'),
    },
    {
        "id": "M8",
        "desc": "带 PID 的快速路径不再给真实 PID（结束进程前定位会误伤）",
        "file": "app/environment.py",
        "old": '                {"name": name, "pid": int(pid), "cpu_percent": round(cpu, 1)}\n',
        "new": '                {"name": name, "pid": 0, "cpu_percent": round(cpu, 1)}  # MUTATION\n',
    },
]


def run_tests():
    proc = subprocess.run(
        [PY, "-m", "pytest", *TESTS, "-q", "--no-header", "-x"],
        cwd=ROOT, capture_output=True, text=True, timeout=900,
    )
    return proc.returncode, proc.stdout + proc.stderr


def syntax_ok(path):
    try:
        ast.parse(path.read_text(encoding="utf-8"))
        return True
    except SyntaxError:
        return False


def main():
    # 开局基线闸门：基线本身红（环境病/判据坏）时每条变异都会显示「抓住」，
    # 那是假红。照抄 v117 写法，基线不绿直接拒跑，不计入任何变异结论。
    baseline_rc, baseline_out = run_tests()
    print("基线 returncode=%d（应为 0）" % baseline_rc)
    if baseline_rc != 0:
        print("基线不绿，变异无意义，先修判据")
        print(baseline_out[-2000:])
        return 2

    results = []
    for mut in MUTATIONS:
        path = ROOT / mut["file"]
        original = path.read_text(encoding="utf-8")

        hits = original.count(mut["old"])
        if hits != 1:
            print(f"[{mut['id']}] 锚命中 {hits} 次（必须恰为 1）→ 跳过，不算结果")
            results.append((mut["id"], "ANCHOR_ERROR", hits))
            continue

        # 注入和后续步骤全包进 try/finally：run_tests 抛异常（解释器路径错、
        # 超时、Ctrl+C 中断）时 finally 必把原文写回，绝不把改坏的源码留在工作区。
        try:
            path.write_text(original.replace(mut["old"], mut["new"], 1), encoding="utf-8")
            if not syntax_ok(path):
                print(f"[{mut['id']}] 变异后语法坏了 → 记为变异脚本缺陷")
                results.append((mut["id"], "SYNTAX_ERROR", 0))
                continue

            code, out = run_tests()
            killed = code != 0
            print(f"[{mut['id']}] {'红(抓住)' if killed else '绿(漏网!)'} — {mut['desc']}")

            results.append((mut["id"], "KILLED" if killed else "SURVIVED", 0))
        finally:
            # 还原：直接写回原文 + 字节级核对
            path.write_text(original, encoding="utf-8")
            restored = path.read_text(encoding="utf-8")
            if restored != original:
                path.write_text(original, encoding="utf-8")
                print(f"[{mut['id']}] 还原异常，已按原文覆写")
            if not syntax_ok(path):
                path.write_text(original, encoding="utf-8")
                print(f"[{mut['id']}] 还原后语法坏了，已按原文覆写")

    code, out = run_tests()
    print(f"\n还原后全绿校验: {'PASS' if code == 0 else 'FAIL'}")
    if code != 0:
        print(out[-3000:])

    for rel in ("app/environment.py", "app/proc_snapshot.py"):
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
