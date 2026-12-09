# -*- coding: utf-8 -*-
"""v1.0.24 桌面快捷方式全纳入（基线 abb2596）：改坏必红 + 还原复绿。

- M1：GUI 候选改回 AI 关键词白名单 → Chrome/飞书进不来 →
      test_non_ai_apps_included 必须红
- M2：GUI 上限改回 CLI 的 60 → 中文名被整批截断 →
      test_chinese_names_survive_gui_cap 必须红
- M3：去掉 is_dangerous_app 显式排除 → PowerShell/Python 混进候选 →
      test_dangerous_hosts_excluded 必须红

runner 纪律照抄 v128：MUTATIONS 规范结构（锚体检可识别）、sys.executable、
try/finally 字节级还原、拒绝 rc=4/5（0 收集）、必须有测试结论输出、:: id。
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PY = sys.executable

NEW = "tests/test_desktop_apps_v129.py"
SCANNER = "app/agent_scanner.py"

MUTATIONS = [
    {
        "id": "M1",
        "desc": "GUI 候选改回 AI 关键词白名单",
        "file": SCANNER,
        "old": "        if is_noise(stem) or app_discovery.is_dangerous_app(stem):\n",
        "new": "        if not matches_keyword(stem) or is_noise(stem):  # MUTATION\n",
        "tests": [f"{NEW}::DesktopCandidatesTests::test_non_ai_apps_included"],
    },
    {
        "id": "M2",
        "desc": "GUI 上限改回 60（中文名被截断）",
        "file": SCANNER,
        "old": "MAX_GUI_CANDIDATES = 200\n",
        "new": "MAX_GUI_CANDIDATES = 60  # MUTATION\n",
        "tests": [f"{NEW}::DesktopCandidatesTests::test_chinese_names_survive_gui_cap"],
    },
    {
        "id": "M3",
        "desc": "去掉危险宿主显式排除",
        "file": SCANNER,
        "old": "        if is_noise(stem) or app_discovery.is_dangerous_app(stem):\n",
        "new": "        if is_noise(stem):  # MUTATION 危险宿主放回候选\n",
        "tests": [f"{NEW}::DesktopCandidatesTests::test_dangerous_hosts_excluded",
                  "tests/test_g5_roster.py::GuiCollectorTests::test_dangerous_host_excluded_when_whitelist_removed"],
    },
]


def run_tests(test_ids):
    proc = subprocess.run(
        [PY, "-m", "pytest", *test_ids, "-q", "--no-header", "-p", "no:cacheprovider"],
        # 父进程默认按 locale 解码（中文 Windows = GBK），子进程写的是 UTF-8：
        # 判据输出里只要出现非 GBK 字节就在 reader 线程炸掉、stdout 变空，
        # 脚本自带的「必须有测试结论」守卫随即误报。钉死 UTF-8 + 容错解码。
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


def _baseline_targets():
    """把各条变异登记的测试 id 还原成目标测试文件——基线跑整份文件。

    工单要求基线跑「脚本自己的目标测试文件」；只跑 id 的话，往目标文件里
    新加的用例不在基线里，闸门会漏（破坏性验证就测不出来）。
    """
    files = []
    for mut in MUTATIONS:
        for test_id in mut["tests"]:
            head = test_id.split("::")[0]
            if not head.endswith(".py"):
                parts = head.split(".")
                head = ""
                for size in range(len(parts), 0, -1):
                    candidate = "/".join(parts[:size]) + ".py"
                    if (ROOT / candidate).exists():
                        head = candidate
                        break
                if not head:
                    head = test_id  # 认不出来就原样交给 pytest，让它自己报错
            if head not in files:
                files.append(head)
    return files


def main():
    # 开局基线闸门（照抄 v117/v114）：基线本身红（环境病/判据坏）时，每条变异
    # 都会显示「抓住」，那是假红。必须在任何变异注入、任何源码修改之前跑；
    # 基线不绿直接拒跑，不输出任何 RED/MISS 变异结论。
    baseline_targets = _baseline_targets()
    try:
        baseline_red, baseline_tail = run_tests(baseline_targets)
    except RuntimeError as exc:
        print("基线不绿，变异无意义，先修判据（判据没跑起来：%s）" % exc)
        return 2
    baseline_rc = 1 if baseline_red else 0
    print("基线 %s returncode=%d（应为 0）" % (baseline_targets, baseline_rc))
    if baseline_rc != 0:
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
