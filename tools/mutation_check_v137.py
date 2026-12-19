# -*- coding: utf-8 -*-
"""v1.0.37 S6 关键分支：改坏必红 + 还原复绿。

- M1：演示模式开关永远关闭（demo_message 恒 None）→ ChatWorker 演示仍会走真实 API
      → test_chat_worker_call_model_uses_demo_without_network 必须红
- M2：数据去向确认标记永远视为已确认 → 老配置升级后不再提示
      → test_needs_notice_only_when_key_configured_and_unacked 必须红
- M3：ChatWorker._call_model 去掉演示分支 → 演示模式仍走 call_api
      → test_chat_worker_call_model_uses_demo_without_network 必须红

runner 纪律照抄 v136。
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PY = sys.executable

DEMO = "app/demo_mode.py"
NOTICE = "app/data_notice.py"
CLIENT = "app/ai_client.py"
TEST = "tests/test_demo_and_notice.py"

MUTATIONS = [
    {
        "id": "M1",
        "desc": "演示模式开关永远关闭",
        "file": DEMO,
        "old": "    if not is_enabled(config):\n        return None\n",
        "new": "    if True:  # MUTATION 演示模式永不生效\n        return None\n",
        "tests": [f"{TEST}::DemoModeTests::test_chat_worker_call_model_uses_demo_without_network"],
    },
    {
        "id": "M2",
        "desc": "数据去向确认永远视为已确认",
        "file": NOTICE,
        "old": "        return bool(ack) and ack == str(provider or provider_of(config))\n",
        "new": "        return True  # MUTATION 永远已确认\n",
        "tests": [f"{TEST}::DataNoticeTests::test_needs_notice_only_when_key_configured_and_unacked"],
    },
    {
        "id": "M3",
        "desc": "ChatWorker 去掉演示分支",
        "file": CLIENT,
        "old": "        demo = demo_mode.demo_message(messages, self.config)\n        if demo is not None:\n            return demo\n",
        "new": "        demo = None  # MUTATION 不走演示分支\n        if demo is not None:\n            return demo\n",
        "tests": [f"{TEST}::DemoModeTests::test_chat_worker_call_model_uses_demo_without_network"],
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
    targets = ["tests/test_demo_and_notice.py"]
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
