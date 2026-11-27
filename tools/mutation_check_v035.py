# -*- coding: utf-8 -*-
"""v0.35.0 变异验证：站点入口解析的 6 个核心改动点改坏必红，字节级还原。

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
        "name": "A. Agnes 官方入口改回猜的域名",
        "file": "app/site_registry.py",
        "old": '        "https://platform.agnes-ai.com",\n',
        "new": '        "https://aigenesis.com",  # MUTATION\n',
        "tests": ["tests.test_site_registry.SiteRegistryTests.test_chinese_brand_resolves_to_official_agnes_urls"],
    },
    {
        "name": "B. site_lookup 工具不再暴露给模型",
        "file": "app/ai_client.py",
        "old": '            "name": "site_lookup",\n',
        "new": '            "name": "site_lookup_off",  # MUTATION\n',
        "tests": ["tests.test_site_registry.SiteRegistryTests.test_tool_schema_exposes_site_lookup"],
    },
    {
        "name": "C. 提示词里的网址铁律被删",
        "file": "app/ai_client.py",
        "old": '    "网址铁律（v0.35.0）：用户说的是平台名',
        "new": '    "网址铁律已删：用户说的是平台名',  # MUTATION
        "tests": ["tests.test_site_registry.SiteRegistryTests.test_prompt_forbids_pronunciation_guessing"],
    },
    {
        "name": "D. 确认文案不再标注未核实网址",
        "file": "app/capabilities.py",
        "old": '    if not url or site_registry.is_known_url(url):\n        return label',
        "new": '    if True:  # MUTATION\n        return label',
        "tests": ["tests.test_site_registry.SiteRegistryTests.test_unverified_url_is_flagged_in_confirmation_label"],
    },
    {
        "name": "E. 按父子域排序（把文档站当国际站入口）",
        "file": "app/site_registry.py",
        "old": '        found.sort(key=lambda site: 0 if _host(site["url"]) == preferred else 1)',
        "new": '        found.sort(key=lambda site: 0 if preferred.endswith("." + _host(site["url"])) else 1)  # MUTATION',
        "tests": ["tests.test_site_registry.SiteRegistryTests.test_multiple_sites_sorted_by_current_api_host"],
    },
    {
        "name": "F. site_lookup 只读分发被拆",
        "file": "app/ai_client.py",
        "old": '    if name == "site_lookup":\n',
        "new": '    if name == "site_lookup_mutated":  # MUTATION\n',
        "tests": ["tests.test_site_registry.SiteRegistryTests.test_readonly_dispatch_uses_configured_channel_as_hint"],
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
