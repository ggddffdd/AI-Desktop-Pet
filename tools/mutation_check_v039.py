# -*- coding: utf-8 -*-
"""v0.39.0 变异验证：模型显示名不得当 API ID 的 4 个改动点改坏必红，字节级还原。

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
        "name": "A. resolve_model_name 的 label→model 映射被删",
        "file": "app/providers.py",
        "old": '        if text == label or (label and normalized == _normalize(label)):\n            return item["model"]\n',
        "new": '        if text == label and False:  # MUTATION\n            return item["model"]\n',
        "tests": [
            "tests.test_model_name_resolution.ResolveModelNameTests.test_all_preset_labels_map_to_real_model",
            "tests.test_model_name_resolution.ResolveModelNameTests.test_real_bad_config_value",
        ],
    },
    {
        "name": "B. 发送入口 _request_parts 净化被删",
        "file": "app/ai_client.py",
        "old": '    model = providers.resolve_model_name(model_override or ai.get("model", "deepseek-chat"))\n',
        "new": '    model = model_override or ai.get("model", "deepseek-chat")  # MUTATION\n',
        "tests": [
            "tests.test_model_name_resolution.RequestPartsSanitizationTests.test_bad_stored_model_sanitized_in_request",
            "tests.test_model_name_resolution.RequestPartsSanitizationTests.test_model_override_also_sanitized",
            "tests.test_model_name_resolution.RequestPartsSanitizationTests.test_intent_classification_sanitized",
        ],
    },
    {
        "name": "C. 保存入口 _save 净化被删",
        "file": "app/settings_panel.py",
        "old": '        model = providers.resolve_model_name(self.model_combo.currentText().strip())\n',
        "new": '        model = self.model_combo.currentText().strip()  # MUTATION\n',
        "tests": ["tests.test_model_name_resolution.SaveEntrySanitizationTests.test_save_uses_resolver"],
    },
    {
        "name": "D. 全角逗号归一化被删（ASCII 变体不再命中）",
        "file": "app/providers.py",
        "old": '                 .replace("，", ",").replace(" ", ""))\n',
        "new": '                 .replace(" ", ""))\n',  # MUTATION
        "tests": ["tests.test_model_name_resolution.ResolveModelNameTests.test_ascii_paren_variant"],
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
            failed.append((mutation["name"], f"变异点数量异常：{count}（预期 1）"))
            continue
        try:
            mutated = original.replace(mutation["old"], mutation["new"], 1)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(mutated)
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
        for target in mutation["tests"]:
            code, output = run_test(target)
            if code != 0:
                failed.append((mutation["name"], f"还原后判据仍红：{target}"))
                print(f"  [RESTORE FAIL] {target}\n{output}")
            else:
                print(f"  [RESTORED GREEN] {mutation['name']} :: {target}")

    print("\n=== 变异验证汇总 ===")
    if failed:
        for name, reason in failed:
            print(f"FAIL  {name}: {reason}")
        return 1
    print(f"PASS  {len(MUTATIONS)}/{len(MUTATIONS)} 轮改坏必红 + 还原必绿")
    return 0


if __name__ == "__main__":
    sys.exit(main())
