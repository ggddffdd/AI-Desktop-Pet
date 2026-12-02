"""v1.0.2 变异校验：UI 刻度与硬伤的判据，改坏必红。

铁律：真实改源码 → 跑对应测试 → 原文精确定位还原（不用 git restore）。
还原判据用源码逐字节比对，与测试环境无关。

这一轮的约定是「修硬伤、视觉零变化」。判据必须能证明两件事：
- **改坏了要红**：颜色退回不达标、高度不统一、字体挑错，都要被测出来。
- **改过头也要红**：顺手引入新字号 / 抹平别人自定的高度，同样要被拦住。
  后一半比前一半更重要——它防止这次收口在以后被慢慢撑开。

6 个变异点各对应一次真实退化：

1. 说明文字色退回 #888780（3.61 对比度）→ 可读性判据必须红
2. 控件高度改成 20（输入框文字贴边、与下拉错位）→ 尺度判据必须红
3. apply_control_height 覆盖已有 min-height → 「不抹平别人高度」判据必须红
4. font_css 顺手补默认色 → 「不悄悄改外观」判据必须红
5. pick_font_family 不再优先微软雅黑 UI → 字体判据必须红
6. 圆角三档改成新造的值 → 「不引入新刻度」判据必须红
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

THEME = os.path.join(ROOT, "app", "ui_theme.py")
TEST = "tests/test_ui_theme.py"


def read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def run_tests():
    proc = subprocess.run(
        [PY, "-m", "pytest", TEST, "-q", "--no-header", "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="ignore",
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


MUTATIONS = [
    (
        "1. 说明文字退出达标色：TEXT_MUTED 退回 #888780（3.61 对比度）",
        THEME,
        'TEXT_MUTED = "#5F5E5A"',
        'TEXT_MUTED = "#888780"',
    ),
    (
        "2. 控件高度退回 20px（输入框文字贴边、与下拉错位）",
        THEME,
        "CONTROL_HEIGHT = 22",
        "CONTROL_HEIGHT = 20",
    ),
    (
        "3. apply_control_height 覆盖面板自定的高度（把别人的 34px 抹成 22px）",
        THEME,
        """        if "min-height" in old:            # 已经有了就不再叠加
            continue""",
        """        if False:            # 变异：不再尊重已有高度
            continue""",
    ),
    (
        "4. font_css 顺手补默认色（逐项迁移时悄悄改外观）",
        THEME,
        """    if color is not None:
        parts.append("color: %s" % color)""",
        """    parts.append("color: %s" % (color or TEXT_PRIMARY))""",
    ),
    (
        "5. 字体优先级改掉：不再优先微软雅黑 UI（中文回退到系统默认）",
        THEME,
        """FONT_FAMILY_STACK = (
    "Microsoft YaHei UI",""",
        """FONT_FAMILY_STACK = (
    "Segoe UI",""",
    ),
    (
        "6. 圆角三档新造数值（RADIUS_LARGE 10→12，等于引入新刻度）",
        THEME,
        "RADIUS_LARGE = 10",
        "RADIUS_LARGE = 12",
    ),
]


def main():
    baseline_ok, baseline_out = run_tests()
    if baseline_ok != 0:
        print("基线测试未通过，先修好再谈变异：")
        print(baseline_out[-2000:])
        return 2
    print("基线：测试全绿\n")

    failures = []
    for title, path, original, broken in MUTATIONS:
        source = read(path)
        if original not in source:
            print(f"[SKIP] {title}\n       变异点未找到（源码已变），判据可能已失效")
            failures.append(title)
            continue

        before = read(path)
        try:
            write(path, source.replace(original, broken, 1))
            code, out = run_tests()
        finally:
            write(path, before)

        restored = read(path)
        clean = restored == before
        if code == 0:
            print(f"[MISS] {title}\n       改坏了但测试没红——判据太弱")
            failures.append(title)
        elif not clean:
            print(f"[DIRTY] {title}\n       测试红了，但源码没还原干净")
            failures.append(title)
        else:
            print(f"[RED ] {title}")

    print()
    if failures:
        print(f"未通过 {len(failures)}/{len(MUTATIONS)}：")
        for item in failures:
            print("  - " + item)
        return 1
    print(f"全部 {len(MUTATIONS)} 个变异点都变红，且源码逐字节还原。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
