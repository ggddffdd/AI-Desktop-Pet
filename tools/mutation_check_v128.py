# -*- coding: utf-8 -*-
"""v1.0.23 英文动作词意图判据（基线 ecbd4d9）：改坏必红 + 还原复绿。

- M1：去掉英文动词分支 → 英文 open/launch 意图不再放行 →
      test_english_intent_fires_l2_correction / test_regex_accepts_english_open_verbs 必须红
- M2：去掉词边界 \b → opened/reopen 子串也命中 →
      test_regex_word_boundary_no_partial_match 必须红

runner 纪律照抄 v127：sys.executable、try/finally 字节级还原、拒绝 rc=4/5
（0 收集）、必须有测试结论输出、test id 用 :: 写法。
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PY = sys.executable

NEW = "tests/test_asr_english_intent_v128.py"
VOICE = "app/voice.py"

MUTATIONS = [
    {
        "id": "M1",
        "desc": "去掉英文动作词分支",
        "file": VOICE,
        "old": '    r"|\\b(?:open|launch|start|run)\\b",\n',
        "new": '    r"|(?!)(?:open|launch|start|run)\\b",  # MUTATION 永不匹配\n',
        "tests": [f"{NEW}::EnglishActionIntentTests::test_english_intent_fires_l2_correction",
                  f"{NEW}::EnglishActionIntentTests::test_regex_accepts_english_open_verbs"],
    },
    {
        "id": "M2",
        "desc": "英文动词去掉词边界（opened/reopen 子串误命中）",
        "file": VOICE,
        "old": '    r"|\\b(?:open|launch|start|run)\\b",\n',
        "new": '    r"|(?:open|launch|start|run)",  # MUTATION\n',
        "tests": [f"{NEW}::EnglishActionIntentTests::test_regex_word_boundary_no_partial_match"],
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
