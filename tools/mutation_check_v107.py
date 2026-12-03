#!/usr/bin/env python
"""v1.0.7 变异检查：把置信度机制逐处改坏，确认判据真的会变红。

设计原则（与项目既有 mutation_check_v*.py 一致）：
- 每处变异先在源文件里定位唯一锚文本（带行首缩进，避免 `if` 命中 `elif`），
  改坏 -> 跑指定测试 -> 断言变红 -> 按原文还原 -> 断言还原后变绿。
- 绝不使用 `git restore` 还原（会连带冲掉未提交的其他改动），一律按 `old`
  原文反向替换回去，并逐字节核对。
- 任一环节不符即 FAIL 退出，不静默跳过。
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _pick_python():
    """挑一个装了 pytest 的解释器。

    不能用 sys.executable —— 沙箱默认 python 是 3.13 精简版，没有 pytest，
    直接拿它跑 `-m pytest` 会得到 "No module named pytest"，退出码非 0，
    于是「还原后基线复绿」这一步永远判红。变异本身全红、结论看着没错，
    但双向验证退化成单向，正是这个脚本要防的那类假象。
    """
    candidates = [
        os.environ.get("AI_DESKTOP_PET_PY"),
        r"C:\Users\xyb\AppData\Local\Programs\Python\Python312\python.exe",
        sys.executable,
    ]
    for exe in candidates:
        if not exe or not os.path.exists(exe):
            continue
        probe = subprocess.run(
            [exe, "-c", "import pytest"], capture_output=True
        )
        if probe.returncode == 0:
            return exe
    return sys.executable


PY = _pick_python()

MEMORY = os.path.join(ROOT, "app", "memory.py")
AI_CLIENT = os.path.join(ROOT, "app", "ai_client.py")
PANEL = os.path.join(ROOT, "app", "memory_panel.py")
ROUTES = os.path.join(ROOT, "app", "brain", "tool_routes.py")

TEST_MEMORY = "tests/test_memory.py"
TEST_AGENT = "tests/test_agent.py"


def read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def run_tests(target):
    proc = subprocess.run(
        [PY, "-m", "pytest", target, "-q", "--no-header", "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True,
    )
    out = (proc.stdout + proc.stderr).decode("utf-8", "replace")
    return proc.returncode, out


# (名称, 文件, old, new, 测试目标)
MUTATIONS = [
    (
        "M1 候选默认写成已确认（安全阀失效）",
        AI_CLIENT,
        '            confirmed = bool(arguments.get("confirmed", False))',
        '            confirmed = bool(arguments.get("confirmed", True))',
        TEST_AGENT,
    ),
    (
        "M2 get_facts 不再过滤候选（候选混进事实）",
        MEMORY,
        '                "SELECT key, value FROM facts WHERE confidence=\'confirmed\' "',
        '                "SELECT key, value FROM facts "',
        TEST_MEMORY,
    ),
    (
        "M3 confirm_fact 永远返回 True（谎报成功）",
        MEMORY,
        "            return bool(cursor.rowcount)",
        "            return True",
        TEST_MEMORY,
    ),
    (
        "M4 注入时候选不再标注未确认（猜测混进事实）",
        MEMORY,
        '                "【模型自记的候选偏好（未经用户确认，只作参考——"',
        '                "【模型自记的候选偏好（只作参考——"',
        TEST_MEMORY,
    ),
    (
        "M5 老库迁移不给默认值（老事实全变空）",
        MEMORY,
        "                    \"ALTER TABLE facts ADD COLUMN confidence TEXT NOT NULL \"\n"
        "                    \"DEFAULT 'confirmed'\"",
        "                    \"ALTER TABLE facts ADD COLUMN confidence TEXT NOT NULL \"\n"
        "                    \"DEFAULT 'candidate'\"",
        TEST_MEMORY,
    ),
    (
        "M6 已确认预算不再独立（候选能把事实挤掉）",
        MEMORY,
        "        confirmed_budget = int(max_chars * 2 / 3) if candidates else max_chars",
        "        confirmed_budget = max_chars",
        TEST_MEMORY,
    ),
    (
        "M7 面板不下发确认（用户没有出口）",
        PANEL,
        "            changed = store.confirm_fact(key)",
        "            changed = False",
        "tests/test_memory_panel.py",
    ),
    (
        "M8 confirm_fact 没进核心工具集（路由一开就被裁掉）",
        ROUTES,
        '    "agent_register", "agent_scan", "remember_fact", "recall_fact", "confirm_fact",',
        '    "agent_register", "agent_scan", "remember_fact", "recall_fact",',
        TEST_MEMORY,
    ),
]


def main():
    print("解释器：%s" % PY)
    results = []
    for name, path, old, new, target in MUTATIONS:
        text = read(path)
        hits = text.count(old)
        if hits != 1:
            print("[FAIL] %s：锚命中 %d 次（必须恰好 1 次），跳过即为不合格" % (name, hits))
            results.append(False)
            continue

        write(path, text.replace(old, new, 1))
        try:
            code, out = run_tests(target)
            red = code != 0
            print("[%s] %s" % ("红" if red else "绿(预期红!)", name))
            if not red:
                for line in out.strip().splitlines()[-6:]:
                    print("      | " + line)
            results.append(red)
        finally:
            restored = read(path).replace(new, old, 1)
            write(path, restored)
            if read(path) != text:
                print("[FAIL] %s：还原不干净！" % name)
                results.append(False)
                continue

        code, out = run_tests(target)
        if code != 0:
            print("[FAIL] %s：还原后仍然红（基线不绿）" % name)
            for line in out.strip().splitlines()[-6:]:
                print("      | " + line)
            results.append(False)
        else:
            print("     还原后绿 ✓")

    print()
    passed = sum(1 for r in results if r)
    print("变异 %d/%d 全部被抓住" % (passed, len(MUTATIONS)))
    return 0 if passed == len(MUTATIONS) else 1


if __name__ == "__main__":
    sys.exit(main())
