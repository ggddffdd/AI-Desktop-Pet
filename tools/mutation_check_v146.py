# -*- coding: utf-8 -*-
"""v1.0.47 空转误判/漏判修复：改坏必红 + 还原复绿。

- M1：动作执行后不做 after_action 降级 → 成功后仍把「已请求」当嘴炮催办
      → test_after_action_final_does_not_trigger_extra_nudge 必须红
- M2：去掉「声称调工具却问可以吗」判据 → T4 类空话又被当合法澄清放行
      → test_t4_permission_question_with_tool_intent_flagged 必须红
- M3：新承诺词表不进 _is_promise → T1 类空话漏网
      → test_t1_new_promise_words_flagged 必须红

runner 纪律照抄 v145。
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PY = sys.executable

HP = "app/brain/hollow_promise.py"
TEST = "tests/test_hollow_v1129.py"

MUTATIONS = [
    {
        "id": "M1",
        "desc": "动作执行后仍按谎称判空转",
        "file": HP,
        "old": "    if after_action:\n        return _promise_style_hollow(t)\n",
        "new": "    if False:  # MUTATION 去掉 after_action 降级\n        return _promise_style_hollow(t)\n",
        "tests": [f"{TEST}::HollowV1129WorkerTests::test_after_action_final_does_not_trigger_extra_nudge"],
    },
    {
        "id": "M2",
        "desc": "去掉声称调工具却反问可以吗的判据",
        "file": HP,
        "old": "    if _asks_permission_for_tool_call(t):\n        return True\n",
        "new": "    if False:  # MUTATION 去掉 permission-ask 判据\n        return True\n",
        "tests": [f"{TEST}::HollowV1129DetectorTests::test_t4_permission_question_with_tool_intent_flagged"],
    },
    {
        "id": "M3",
        "desc": "新承诺词表不进 _is_promise",
        "file": HP,
        "old": "    return (any(p in text for p in _HOLLOW_PROMISE_WORDS + _HOLLOW_PROMISE_WORDS_V1129)\n",
        "new": "    return (any(p in text for p in _HOLLOW_PROMISE_WORDS)  # MUTATION 丢新词表\n",
        "tests": [f"{TEST}::HollowV1129DetectorTests::test_t1_new_promise_words_flagged"],
    },
]


def run_tests(test_ids):
    proc = subprocess.run(
        [PY, "-m", "pytest", *test_ids, "-q", "--no-header", "-p", "no:cacheprovider"],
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


def main():
    targets = [TEST]
    try:
        baseline_red, baseline_tail = run_tests(targets)
    except RuntimeError as exc:
        print("基线不绿，变异无意义，先修判据（判据没跑起来：%s）" % exc)
        return 2
    print("基线 %s returncode=%d（应为 0）" % (targets, 1 if baseline_red else 0))
    if baseline_red:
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
