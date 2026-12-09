# -*- coding: utf-8 -*-
"""v1.0.22 通用 ASR 同音纠错（基线 50c36ac）：改坏必红 + 还原复绿。

验证多音字误听修复不是摆设：
- M1：逐字读音改回单读音（去掉 heteronym）→ test_polyphone_has_all_readings /
       test_polyphone_name_corrected 必须红
- M2：去掉 L2 的第二条逐字判定路径 → test_polyphone_name_corrected 必须红
- M3：逐字路径 limit 从 0 放宽到 1 → test_unrelated_names_not_corrected
       （质朴轻盈误伤）必须红
- M4：打字入口加回「含文/玩才纠错」门槛 → test_no_hardcoded_wen_wan_gate 必须红

runner 纪律照抄 v126：sys.executable、try/finally 字节级还原、拒绝 rc=4/5
（0 收集）、必须有测试结论输出、test id 用 :: 写法。
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PY = sys.executable

NEW = "tests/test_asr_polyphone_v127.py"
VOICE = "app/voice.py"
TEXT_UTILS = "app/text_utils.py"
CHAT_PANEL = "app/chat_panel.py"

MUTATIONS = [
    {
        "id": "M1",
        "desc": "逐字读音去掉 heteronym（多音字只剩单读音）",
        "file": TEXT_UTILS,
        "old": "            rows = pinyin(char, heteronym=True, style=Style.NORMAL)\n",
        "new": "            rows = pinyin(char, style=Style.NORMAL)  # MUTATION\n",
        "tests": [f"{NEW}::CharReadingSetsTests::test_polyphone_has_all_readings",
                  f"{NEW}::GeneralCorrectionTests::test_polyphone_name_corrected"],
    },
    {
        "id": "M2",
        "desc": "去掉 L2 逐字读音第二判定路径",
        "file": VOICE,
        "old": "                if _reading_sets_match(segment_sets, name_sets, limit=0):\n",
        "new": "                if False:  # MUTATION：禁用逐字路径\n",
        "tests": [f"{NEW}::GeneralCorrectionTests::test_polyphone_name_corrected"],
    },
    {
        "id": "M3",
        "desc": "逐字路径 limit 放宽到 1（质朴轻盈误伤回归）",
        "file": VOICE,
        "old": "                if _reading_sets_match(segment_sets, name_sets, limit=0):\n",
        "new": "                if _reading_sets_match(segment_sets, name_sets, limit=1):  # MUTATION\n",
        "tests": [f"{NEW}::GeneralCorrectionTests::test_unrelated_names_not_corrected"],
    },
    {
        "id": "M4",
        "desc": "打字入口加回「含文/玩才纠错」门槛",
        "file": CHAT_PANEL,
        "old": "        if text:\n            try:\n                from . import voice\n",
        "new": ("        if text and any(ch in text for ch in (\"文\", \"玩\")):  # MUTATION\n"
                "            try:\n"
                "                from . import voice\n"),
        "tests": [f"{NEW}::TypingEntryTests::test_no_hardcoded_wen_wan_gate"],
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
