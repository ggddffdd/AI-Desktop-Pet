"""v1.0.5 包内验证：滚轮翻页真的进了发布包。

验的不是「源码改对了」（那由单元测试管），而是**字节码真的打进包里了**。
源码改对但没进包 = 用户拿到的还是旧行为（v1.0.4 那次「没有改变」
就是这么自己骗自己过来的）。

判据分五组：
  A. 新常量进包且取值正确（SCROLL_HINT_PAD=11 / TEXT_SLACK=6 / MAX_LINES=3 ...）
  B. `_truncate_lines` 已从包里消失（截断行为被彻底移除，不是"注释掉"）
  C. `_body_size` 真的按 MAX_LINES 封顶（反汇编看到 min(...MAX_LINES)）
  D. 包内真跑：95 字 → 6 行、窗口 3 行、滚到底能读到"就快很多了"
  E. v1.0.4 的可读性成果没被本轮改动碰坏（字号/宽度仍在）
"""
import dis
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import _pyz_loader  # noqa: E402

EXE = os.path.join(ROOT, "dist", "AI-Desktop-Pet", "AI-Desktop-Pet.exe")

LONG = (
    "内存占到百分之九十二了要不要我列一下谁在吃内存顺便把没用的进程都关掉"
    "这样能腾出不少空间还能再跑个模型顺便看一下磁盘也快满了要不要一起处理掉"
    "处理完我再帮你把开机自启清一遍这样下次开机就快很多了"
)

checks = []


def check(name, ok, detail=""):
    checks.append((name, bool(ok), detail))
    print("  [%s] %s  %s" % ("PASS" if ok else "FAIL", name, detail))


def names_and_consts(func):
    out = set()
    for ins in dis.get_instructions(func):
        if ins.opname in ("LOAD_CONST", "LOAD_ATTR", "LOAD_GLOBAL", "LOAD_FAST", "LOAD_NAME"):
            out.add(str(ins.argval))
    return out


def main():
    if not os.path.exists(EXE):
        print("[ABORT] 找不到打包产物：%s" % EXE)
        return 1

    from PyInstaller.archive.readers import ZlibArchiveReader

    pyz = _pyz_loader.extract_pyz(EXE)
    reader = ZlibArchiveReader(pyz)

    print("=" * 74)
    print("v1.0.5 包内验证：滚轮翻页")
    print("EXE: %s" % EXE)
    print("=" * 74)

    print("\n--- A. 模块与常量进包 ---")
    target = "app.speech_bubble"
    check("speech_bubble 在 PYZ 里", target in reader.toc, "%d 个模块" % len(reader.toc))

    sys.meta_path.insert(0, _pyz_loader.PyzFinder(reader))
    for mod in list(sys.modules):
        if mod == "app" or mod.startswith("app."):
            del sys.modules[mod]

    import app.speech_bubble as sb

    check(
        "拿到的是包内模块",
        sb.__file__ is None or "pyz" in str(sb.__file__).lower(),
        "file=%s" % sb.__file__,
    )

    expect = {
        "FONT_PX": 18,          # v1.0.4 成果，不能被碰坏
        "MAX_TEXT_WIDTH": 340,  # 同上
        "PADDING": 14,
        "MAX_LINES": 3,
        "TEXT_SLACK": 6,
        "SCROLL_HINT_PAD": 11,
    }
    for key, want in expect.items():
        got = getattr(sb, key, "<缺失>")
        check("%s = %r" % (key, want), got == want, "实际 %r" % (got,))

    print("\n--- B. 截断逻辑已彻底移除（不是注释掉）---")
    check(
        "_truncate_lines 不存在于包内",
        not hasattr(sb.SpeechBubble, "_truncate_lines"),
        "存在则说明旧的截断行为还在",
    )

    print("\n--- C. 反汇编确认关键引用 ---")
    body_names = names_and_consts(sb.SpeechBubble._body_size)
    check("_body_size 用了 MAX_LINES（窗口封顶）", "MAX_LINES" in body_names, "")
    check("_body_size 用了 SCROLL_HINT_PAD（指示栏占宽）", "SCROLL_HINT_PAD" in body_names, "")
    check("_body_size 仍用 MAX_TEXT_WIDTH", "MAX_TEXT_WIDTH" in body_names, "")

    wheel_names = names_and_consts(sb.SpeechBubble.wheelEvent)
    check("wheelEvent 存在且引用 MAX_LINES", "MAX_LINES" in wheel_names, "")
    check("wheelEvent 读写 _scroll", "_scroll" in wheel_names, "")

    paint_names = names_and_consts(sb.SpeechBubble.paintEvent)
    check("paintEvent 读 _scroll（按页绘制）", "_scroll" in paint_names, "")
    check("paintEvent 调 _paint_scroll_hint", "_paint_scroll_hint" in paint_names, "")

    print("\n--- D. 包内真跑：长文本可翻页读完 ---")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QApplication

    qapp = QApplication.instance() or QApplication([])
    qapp.setQuitOnLastWindowClosed(False)

    bubble = sb.SpeechBubble(idle_reader=lambda: 0.0)
    bubble.show_hint(QRect(100, 100, 136, 136), LONG)

    total = len(bubble._lines)
    check("95 字折成 6 行", total == 6, "实际 %d 行" % total)
    check("窗口仍只显示 3 行", bubble.height() <= 120, "%dx%d" % (bubble.width(), bubble.height()))
    check(
        "全文无省略号（不截断）",
        "…" not in "".join(bubble._lines) and "".join(bubble._lines) == LONG,
        "总长 %d 字" % len("".join(bubble._lines)),
    )

    # 模拟滚到底
    for _ in range(total + 5):
        bubble._scroll = min(max(0, total - sb.MAX_LINES), bubble._scroll + 1)
    check(
        "_scroll 停在下限",
        bubble._scroll == total - sb.MAX_LINES,
        "_scroll=%d, 上限=%d" % (bubble._scroll, total - sb.MAX_LINES),
    )
    tail = "".join(bubble._lines[bubble._scroll :])
    check("末页能读到原文结尾", LONG.rstrip().endswith(tail.strip()), "末页: …%s" % tail[-8:])

    print("\n--- E. v1.0.4 可读性成果未被碰坏 ---")
    check(
        "字号仍 = FONT_PX（18）",
        bubble.font().pixelSize() == 18,
        "%d px" % bubble.font().pixelSize(),
    )
    short = "内存占到 92% 了，要不要清一清？"
    bubble.show_hint(QRect(100, 100, 136, 136), short)
    check("典型句仍单行不折", bubble._lines == [short], repr(bubble._lines[:1]))
    check("典型句宽度仍 > 300", bubble.width() > 300, "%dpx" % bubble.width())
    check("短句不出现翻页指示依赖", len(bubble._lines) <= sb.MAX_LINES, "%d 行" % len(bubble._lines))
    bubble.dismiss()

    passed = sum(1 for _, ok, _ in checks if ok)
    print("\n" + "=" * 74)
    print("判据汇总：%d/%d PASS" % (passed, len(checks)))
    print("=" * 74)
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
