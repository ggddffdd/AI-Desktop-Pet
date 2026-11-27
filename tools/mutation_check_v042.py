# -*- coding: utf-8 -*-
"""v0.42.0 变异验证：指代确认 + 路径来源 + 拒绝信息带真实目录，
各改动点改坏必红、字节级还原。铁律：绝不用 git restore。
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
        "name": "A. 拒绝信息不再列出真实根目录（退回笼统报错）",
        "file": "app/file_ops.py",
        "old": '        f"当前允许的真实目录是：{allowed}。"\n',
        "new": '        # MUTATION: 不列真实目录\n',
        "tests": [
            "tests.test_v042_confirm_and_path.WhitelistErrorMessageTests.test_reject_message_lists_real_allowed_roots",
        ],
    },
    {
        "name": "B. 拒绝信息不再指向 search_files / 不再制止重建索引",
        "file": "app/file_ops.py",
        "old": '        "不要自己拼用户名；不要用重建索引来掩盖路径写错。"\n',
        "new": '        "请重试。"  # MUTATION: 去掉纠错指引\n',
        "tests": [
            "tests.test_v042_confirm_and_path.WhitelistErrorMessageTests.test_reject_message_points_to_search_files",
        ],
    },
    {
        "name": "C. 指代确认铁律退化成「一律改选」（02-封面 误判回放）",
        "file": "app/ai_client.py",
        "old": '    "这是确认不是改选——直接沿用你上一轮已给出的具体文件和路径（如已放进剪贴板就说明「就是这张」），"\n',
        "new": '    "这一律当成改选——换一个文件再操作。"  # MUTATION\n',
        "tests": [
            "tests.test_v042_confirm_and_path.PromptGuardTests.test_reference_confirmation_rule_present",
        ],
    },
    {
        "name": "D. 路径来源铁律被拆掉（不再禁止自拼用户名）",
        "file": "app/ai_client.py",
        "old": '    "文件路径铁律（v0.42.0）：本机文件操作的路径只能原样使用 search_files 返回的 path 或用户原文给出的路径，"\n',
        "new": '    "文件路径说明："  # MUTATION: 去掉来源约束\n',
        "tests": [
            "tests.test_v042_confirm_and_path.PromptGuardTests.test_path_source_rule_present",
        ],
    },
    {
        "name": "E. 重建索引不再是路径纠错的反面教材",
        "file": "app/ai_client.py",
        "old": '    "路径写错不要靠重建索引补救——重建索引只刷新元数据，改不了拼错的用户名，别拿它当万能药。"\n',
        "new": '    "路径写错时可以重建索引试试。"  # MUTATION\n',
        "tests": [
            "tests.test_v042_confirm_and_path.PromptGuardTests.test_reindex_is_not_a_path_fix",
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
