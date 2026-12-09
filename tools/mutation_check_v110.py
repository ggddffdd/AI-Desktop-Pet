#!/usr/bin/env python
"""v1.0.10 变异检查：打开软件"嘴炮循环"修复的判据体检。

设计原则与 v107/v108/v109 一致：
- 每条变异先在源文件定位唯一锚（带行首缩进），改坏 -> 跑指定测试 -> 断言变红
  -> 按原文反向替换还原 -> 断言还原后变绿。
- 绝不用 git restore（会冲掉未提交的其它改动），还原后逐字节核对。
- 任一步不符即 FAIL，不静默跳过。

覆盖：真机漏网的两类说法（现在发起/真正发起、会有确认框/打开前会有确认）、
词表接线（加了词但检测函数没用上等于没修）、以及如实承认句不被误伤。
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
HOLLOW = os.path.join(ROOT, "app", "brain", "hollow_promise.py")
TEST = "tests/test_hollow_promise.py"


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
        "M1 「现在发起/真正发起」从词表删掉（667/671 原句漏网复发）",
        HOLLOW,
        '    "真正发起", "现在发起", "这就发起", "马上发起", "即将发起",\n',
        '    # 变异：删掉发起类词\n',
        TEST,
    ),
    (
        "M2 「会有确认框/打开前会有确认」从词表删掉（谎称待确认漏网）",
        HOLLOW,
        '    "会有确认框", "打开前会有确认", "会有确认", "确认框会弹出",\n',
        '    # 变异：删掉确认框类词\n',
        TEST,
    ),
    (
        "M3 新词表加了但检测函数没用上（半接线）",
        HOLLOW,
        # v1.1.11 又加了 _HOLLOW_CLAIM_WORDS_V1111，源码改成三个词表相加 + 括号换行。
        # 锚必须跟上，否则这条变异测不到任何东西（v1.0.19 之后的工具轮锚体检查出来的）。
        '    if any(c in t for c in (\n'
        '        _HOLLOW_CLAIM_WORDS + _HOLLOW_CLAIM_WORDS_V1100 + _HOLLOW_CLAIM_WORDS_V1111\n'
        '    )):\n',
        '    if any(c in t for c in _HOLLOW_CLAIM_WORDS):\n',
        TEST,
    ),
    (
        "M4 新词表整段注释掉（等于没修）",
        HOLLOW,
        '_HOLLOW_CLAIM_WORDS_V1100 = (\n'
        '    "真正发起", "现在发起", "这就发起", "马上发起", "即将发起",\n'
        '    "会有确认框", "打开前会有确认", "会有确认", "确认框会弹出",\n'
        ')\n',
        '_HOLLOW_CLAIM_WORDS_V1100 = ()\n',
        TEST,
    ),
    (
        "M5 放宽放行条件：含「没有发起」就一律放行（如实承认句变万能免死金牌）",
        HOLLOW,
        '    if any(c in t for c in (\n'
        '        _HOLLOW_CLAIM_WORDS + _HOLLOW_CLAIM_WORDS_V1100 + _HOLLOW_CLAIM_WORDS_V1111\n'
        '    )):\n'
        '        return True\n'
        '    # v0.75.0 误伤收窄：',
        '    if any(c in t for c in (\n'
        '        _HOLLOW_CLAIM_WORDS + _HOLLOW_CLAIM_WORDS_V1100 + _HOLLOW_CLAIM_WORDS_V1111\n'
        '    )):\n'
        '        if "没有发起" in t:\n'
        '            return False\n'
        '        return True\n'
        '    # v0.75.0 误伤收窄：',
        TEST,
    ),
]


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
    print("变异 %d/%d 精准全红且逐字节还原复绿" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
