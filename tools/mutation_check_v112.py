#!/usr/bin/env python
"""v1.0.12 变异检查：任务台账不再把「什么都没做」记成「已完成」。

每条变异：源文件定位唯一锚（带行首缩进）→ 改坏 → 跑指定测试 → 断言变红
→ 按原文反向替换还原 → 断言还原后变绿。绝不用 git restore。
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _pick_python():
    candidates = [
        os.environ.get("AI_DESKTOP_PET_PY"),
        r"C:\Users\xyb\AppData\Local\Programs\Python\Python312\python.exe",
        sys.executable,
    ]
    for exe in candidates:
        if not exe or not os.path.exists(exe):
            continue
        probe = subprocess.run([exe, "-c", "import pytest"], capture_output=True)
        if probe.returncode == 0:
            return exe
    return sys.executable


PY = _pick_python()
WORKER = os.path.join(ROOT, "app", "ai_client.py")
PANEL = os.path.join(ROOT, "app", "chat_panel.py")
TEST = "tests/test_task_ledger_v112.py"

# ai_client 收尾：零调用硬前提被摘掉 → 只读调用过也判「什么都没做」
CLAIM_GUARD = (
    "                        self._run_tool_calls == 0\n"
    "                        and not any(self._run_counts.values())\n"
)
CLAIM_GUARD_BAD = (
    "                        True\n"
    "                        and True\n"
)

# ai_client 收尾：hollow_blocked 不上抛（台账拿不到信号）
HOLLOW_ASSIGN = "                    self.last_hollow_blocked = bool(hollow_blocked)\n"
HOLLOW_ASSIGN_BAD = "                    self.last_hollow_blocked = False\n"

# chat_panel：嘴炮分支被摘掉 → 台账又记 completed
PANEL_HOLLOW = (
    '        elif bool(getattr(self.worker, "last_hollow_blocked", False)):\n'
)
PANEL_HOLLOW_BAD = (
    '        elif False and bool(getattr(self.worker, "last_hollow_blocked", False)):\n'
)

# chat_panel：谎报分支被摘掉
PANEL_CLAIM = (
    '        elif bool(getattr(self.worker, "last_actionless_claim", False)):\n'
)
PANEL_CLAIM_BAD = (
    '        elif False and bool(getattr(self.worker, "last_actionless_claim", False)):\n'
)

MUTATIONS = [
    (
        "M1 ai_client 摘掉「整轮零工具调用」硬前提",
        WORKER, CLAIM_GUARD, CLAIM_GUARD_BAD, TEST,
    ),
    (
        "M2 ai_client 不上抛 hollow_blocked（台账拿不到信号）",
        WORKER, HOLLOW_ASSIGN, HOLLOW_ASSIGN_BAD, TEST,
    ),
    (
        "M3 chat_panel 摘掉嘴炮硬拦分支（台账又记 completed）",
        PANEL, PANEL_HOLLOW, PANEL_HOLLOW_BAD, TEST,
    ),
    (
        "M4 chat_panel 摘掉零调用谎报分支",
        PANEL, PANEL_CLAIM, PANEL_CLAIM_BAD, TEST,
    ),
]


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
    return proc.returncode, (proc.stdout + proc.stderr).decode("utf-8", "replace")


def main():
    # 开局基线闸门（照抄 v117/v114）：基线本身红（环境病/判据坏）时，每条变异
    # 都会显示「抓住」，那是假红。必须在任何变异注入、任何源码修改之前跑；
    # 基线不绿直接拒跑，不输出任何 抓住/漏网 结论。
    baseline_rc, baseline_out = run_tests(TEST)
    print("基线 %s returncode=%d（应为 0）" % (TEST, baseline_rc))
    if baseline_rc != 0:
        print("基线不绿，变异无意义，先修判据")
        print(baseline_out[-2000:])
        return 2

    print("解释器：%s" % PY)
    results = []
    for name, path, old, new, target in MUTATIONS:
        text = read(path)
        hits = text.count(old)
        if hits != 1:
            print("[FAIL] %s：锚命中 %d 次（必须恰好 1 次）" % (name, hits))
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
            write(path, read(path).replace(new, old, 1))
            if read(path) != text:
                print("[FAIL] %s：还原不干净！" % name)
                results.append(False)
                continue

        code, out = run_tests(target)
        if code != 0:
            print("[FAIL] %s：还原后仍红" % name)
            for line in out.strip().splitlines()[-6:]:
                print("      | " + line)
            results.append(False)
        else:
            print("     还原后绿 ✓")

    print()
    print("变异 %d/%d 精准全红且逐字节还原复绿" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
