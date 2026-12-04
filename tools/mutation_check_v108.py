#!/usr/bin/env python
"""v1.0.8 变异检查：审核报告 P1「窗口还在 ≠ 操作成功」修复的判据体检。

设计原则与 v107 一致：
- 每条变异先在源文件定位唯一锚（带行首缩进），改坏 -> 跑指定测试 -> 断言变红
  -> 按原文反向替换还原 -> 断言还原后变绿。
- 绝不用 git restore（会冲掉未提交的其它改动），还原后逐字节核对。
- 任一步不符即 FAIL，不静默跳过。

覆盖两条链路：
1. 验证器层（ui_actions）：有副作用的动作必须落 None，只读动作保留 True；
2. 归一化层（action_result）：执行证据 fill_verified / opened / 点后 verified
   必须真的影响状态，且证据字段不得误伤其它动作。
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _pick_python():
    """挑一个装了 pytest 的解释器（沙箱默认 python 3.13 没有 pytest）。"""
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

UI_ACTIONS = os.path.join(ROOT, "app", "ui_actions.py")
ACTION_RESULT = os.path.join(ROOT, "app", "action_result.py")

TEST_UI = "tests/test_ui_actions.py"
TEST_RESULT = "tests/test_action_result.py"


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
        "M1 无后置证据的验证器改回 True（窗口还在就算成功）",
        UI_ACTIONS,
        '    return None, (\n        f"目标窗口【{fp[\'title\']}】仍在，但这不代表动作生效；"',
        '    return True, (\n        f"目标窗口【{fp[\'title\']}】仍在，但这不代表动作生效；"',
        TEST_UI,
    ),
    (
        "M2 ui_click 验证器改回窗口指纹（审核报告 P1 原样回退）",
        UI_ACTIONS,
        '    "ui_click": _verify_no_postcondition,',
        '    "ui_click": _verify_window_still_there,',
        TEST_UI,
    ),
    (
        "M3 只读动作也被降级（read_ui_tree 误伤）",
        UI_ACTIONS,
        '    "read_ui_tree": _verify_window_still_there,',
        '    "read_ui_tree": _verify_no_postcondition,',
        TEST_UI,
    ),
    (
        "M4 读回失败不降级（fill_verified=None 仍记成功）",
        ACTION_RESULT,
        '                    verified = None\n'
        '                    warning = "读回验证无法自动完成，请目视核对。"',
        '                    warning = "读回验证无法自动完成，请目视核对。"',
        TEST_RESULT,
    ),
    (
        "M5 读回一致被误降级（fill_verified=True 不算成功）",
        ACTION_RESULT,
        '                    verified = True\n'
        '            # v1.0.8：点后复扫 / 标题栏读回的结论也只在执行结果里，verify 看不到。',
        '                    verified = None\n'
        '            # v1.0.8：点后复扫 / 标题栏读回的结论也只在执行结果里，verify 看不到。',
        TEST_RESULT,
    ),
    (
        "M6 点后复扫未确认也记成功（verified=False 不降级）",
        ACTION_RESULT,
        '                elif post is False or post == "partial":\n'
        '                    verified = None',
        '                elif post is False or post == "partial":\n'
        '                    verified = True',
        TEST_RESULT,
    ),
    (
        "M7 opened=False 不降级（会话没打开也算成功）",
        ACTION_RESULT,
        '                verified = True if raw.get("opened") is True else None\n'
        '        elif "message" in raw:',
        '                verified = verified\n'
        '        elif "message" in raw:',
        TEST_RESULT,
    ),
    (
        "M8 opened 证据不限定动作名（误伤派单等同名字段）",
        ACTION_RESULT,
        '            if (name in ("open_chat_conversation", "search_chat_conversation")\n'
        '                    and "opened" in raw):',
        '            if "opened" in raw:',
        TEST_RESULT,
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
