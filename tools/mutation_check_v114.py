"""v1.0.14 磁盘占用归因：变异验证（改坏必红 + 还原复绿）。

铁律（历史踩坑换来）：
1. 锚必须带行首缩进，否则 `if x:` 会匹配到 `elif x:`。
2. **必须断言锚命中次数恰为 1**——命中 2 次比 0 次更危险（脚本照样红，
   但改的是字面相同的另一处，闸其实没动）。
3. 还原一律按 old 原文反向替换 + 逐字节核对，**绝不用 git restore**
   （会冲掉未提交改动）。
4. 跑完必须查源文件语法。
"""
import ast
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PY = sys.executable  # 绝不写死某台机器的路径：换机器/沙箱里找不到解释器会崩在变异注入后
TESTS = ["tests/test_disk_attribution_v114.py", "tests/test_maintenance_health.py"]

MUTATIONS = [
    {
        "id": "M1",
        "desc": "归因写入 _cleanup_preview（武装清理清单）——最该被抓住的违规",
        "file": "app/environment.py",
        # v1.0.18 修锚：v1.0.17 抽出 recycle_bin_usage() 后，environment.py 里
        # 出现第二处 8 空格缩进的 `"armed_cleanup": False,`（212 行回收站 / 307 行归因），
        # 原锚命中 2 次 → 定位器判不唯一、该变异直接失效（等于 v1.0.14 最硬的护栏
        # 闸门被自己人拆了）。锚必须带上归因独有的下一行 `sections` 才能唯一。
        "old": '        "armed_cleanup": False,\n'
               '        "sections": sections,\n',
        "new": '        "armed_cleanup": True,\n'
               '        "sections": sections,\n',
    },
    {
        "id": "M2",
        "desc": "归因谎称已删除（deleted 标志翻转）",
        "file": "app/environment.py",
        "old": '        "deleted": False,\n',
        "new": '        "deleted": True,\n',
    },
    {
        "id": "M3",
        "desc": "next_tool 护栏被归因绕过（改成不存在的工具）",
        "file": "app/maintenance_health.py",
        "old": '            "scan_temp_cleanup",\n',
        "new": '            "auto_delete_everything",\n',
    },
    {
        "id": "M4",
        "desc": "磁盘健康时也采归因（白花 3 秒，性能债）",
        "file": "app/maintenance_health.py",
        "old": "    if needs_attribution:\n",
        "new": "    if True:\n",
    },
    {
        "id": "M5",
        "desc": "coverage 谎称已扫（归因没回来也说 sized_only）",
        "file": "app/maintenance_health.py",
        "old": '            "temp_cleanup": "sized_only" if _has_attribution(signals) else "not_scanned",\n',
        "new": '            "temp_cleanup": "sized_only",\n',
    },
    {
        "id": "M6",
        "desc": "扫描深度放开成全盘扫描（拖垮体检）",
        "file": "app/environment.py",
        "old": "_DISK_ATTRIBUTION_MAX_DEPTH = 2\n",
        "new": "_DISK_ATTRIBUTION_MAX_DEPTH = 64\n",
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
    except SyntaxError as exc:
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

            # 还原：**直接写回 original**（最可靠）。
            # 历史教训：早期版本用「先 replace(old,new) 再 replace(new,old)」反推期望值，
            # 当 new 含 old 子串时（如 M6 把 "= 2" 换成 "= 64"）反推会失真，
            # 于是每轮都误报「还原不干净」，把工具自己的 bug 伪装成产品问题。
            # 现在一律写回原文，再用字节级核对确认。
            results.append((mut["id"], "KILLED" if killed else "SURVIVED", 0))
        finally:
            path.write_text(original, encoding="utf-8")
            restored = path.read_text(encoding="utf-8")
            if restored != original:
                path.write_text(original, encoding="utf-8")
                print(f"[{mut['id']}] 还原异常，已按原文覆写")
            if not syntax_ok(path):
                path.write_text(original, encoding="utf-8")
                print(f"[{mut['id']}] 还原后语法坏了，已按原文覆写")

    # 还原后必须复绿
    code, out = run_tests()
    print(f"\n还原后全绿校验: {'PASS' if code == 0 else 'FAIL'}")
    if code != 0:
        print(out[-3000:])

    for path in (ROOT / "app/environment.py", ROOT / "app/maintenance_health.py"):
        print(f"语法检查 {path.name}: {'OK' if syntax_ok(path) else 'BROKEN'}")

    print("\n=== 汇总 ===")
    for mid, status, hits in results:
        print(f"  {mid}: {status}" + (f" (命中 {hits})" if status == "ANCHOR_ERROR" else ""))
    bad = [r for r in results if r[1] != "KILLED"]
    print(f"\n变异 {len(results) - len(bad)}/{len(results)} 精准全红")
    return 1 if (bad or code != 0) else 0


if __name__ == "__main__":
    sys.exit(main())
