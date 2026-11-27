# -*- coding: utf-8 -*-
"""v0.32.0 变异验证：视觉路由 / 打字纠错 / 同音近似 / GBK 回执改坏必红，字节级还原。

铁律：绝不用 git restore；每轮按字节替换并在 finally 还原原文。
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _mutation_locate import resolve_mutation_path  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

MUTATIONS = [
    {
        "name": "A. 视觉模型硬编码回 deepseek-flash（404 回归）",
        "file": "app/chat_panel.py",
        "old": 'model_override=ProviderAdapter(self.config).vision_model() if image_url else None,',
        "new": 'model_override="deepseek-flash" if image_url else None,  # MUTATION',
        "tests": [
            "tests.test_vision_provider_routing.VisionProviderRoutingTests.test_no_hardcoded_model_override_in_chat_panel",
        ],
    },
    {
        "name": "B. 打字路径不再纠正本机应用名（反复追问回归）",
        "file": "app/chat_panel.py",
        "old": '                corrected = voice.correct_asr_app_names(text)',
        "new": '                corrected = text  # MUTATION',
        "tests": [
            "tests.test_named_app_open_flow.TypedNameCorrectionTests.test_chat_panel_send_uses_name_correction",
        ],
    },
    {
        "name": "C. 同音近似匹配失效（near 永远为空）",
        "file": "app/agent_scanner.py",
        "old": '        elif homophone_only and wanted in {',
        "new": '        elif False and wanted in {  # MUTATION',
        "tests": [
            "tests.test_named_app_open_flow.ScanNameMatchTests.test_exact_and_near_are_separate",
            "tests.test_named_app_open_flow.ScanNameMatchTests.test_scan_query_is_read_only_and_never_registers",
        ],
    },
    {
        "name": "D. agent_scan 不再接受 query（点名传不进去）",
        "file": "app/ai_client.py",
        "old": '        query = arguments.pop("query", None) if isinstance(arguments, dict) else None',
        "new": '        query = None  # MUTATION',
        "tests": [
            "tests.test_named_app_open_flow.ScanNameMatchTests.test_agent_scan_tool_accepts_optional_query",
        ],
    },
    {
        "name": "E. GBK 回退又变回 locale（回执乱码）",
        "file": "app/delegate_cli.py",
        "old": '        for fallback in candidates:',
        "new": '        candidates = [locale.getpreferredencoding(False)]  # MUTATION\n        for fallback in candidates:',
        "tests": [
            "tests.test_delegate_cli.RealOutputEncodingTests.test_decode_output_utf8_and_gbk_both_roundtrip",
        ],
    },
]


def run_test(target):
    result = subprocess.run(
        [PY, "-m", "unittest", target], cwd=ROOT,
        capture_output=True, text=True, timeout=180,
    )
    return result.returncode, (result.stderr or result.stdout)[-1200:]


def main():
    failed = []
    for mutation in MUTATIONS:
        path = resolve_mutation_path(ROOT, mutation["file"], mutation["old"])
        with open(path, "r", encoding="utf-8") as fh:
            original = fh.read()
        count = original.count(mutation["old"])
        if count != 1:
            failed.append((mutation["name"], f"变异点不唯一：{count} 处"))
            continue
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(original.replace(mutation["old"], mutation["new"], 1))
            for target in mutation["tests"]:
                code, output = run_test(target)
                if code == 0:
                    failed.append((mutation["name"], f"判据没变红：{target}"))
                    print(f"  [FAIL] {target}\n{output}")
                else:
                    print(f"  [RED OK] {target}")
        finally:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(original)
        code, output = run_test(mutation["tests"][0])
        if code != 0:
            failed.append((mutation["name"], "还原后判据仍红"))
            print(f"  [RESTORE FAIL]\n{output}")
        else:
            print(f"  [RESTORED GREEN] {mutation['name']}")

    print("\n=== 变异验证汇总 ===")
    if failed:
        for name, reason in failed:
            print(f"FAIL  {name}: {reason}")
        return 1
    print(f"PASS  {len(MUTATIONS)}/{len(MUTATIONS)} 轮改坏必红 + 还原必绿")
    return 0


if __name__ == "__main__":
    sys.exit(main())
