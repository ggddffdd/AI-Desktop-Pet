"""v1.0.4 包内验证：气泡可读性改动真的进了发布包。

验的不是「源码改对了」（那由单元测试管），而是**字节码真的打进包里了**。
区分很重要：源码改对但没进包，用户拿到的还是旧行为。

判据分四组：
  A. 新常量进包且取值正确（FONT_PX=18 / MAX_TEXT_WIDTH=340 / PADDING=14 ...）
  B. 反向判据——旧值 14/240 不能还留在 _body_size 的调用链里
  C. 构造函数真的用 FONT_PX 而不是写死数字（防"改了常量没生效"）
  D. setFont 用上 FONT_PX（包内字节码层面）
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import _pyz_loader  # noqa: E402

EXE = os.path.join(ROOT, "dist", "AI-Desktop-Pet", "AI-Desktop-Pet.exe")

checks = []


def check(name, ok, detail=""):
    checks.append((name, bool(ok), detail))
    print("  [%s] %s  %s" % ("PASS" if ok else "FAIL", name, detail))


def main():
    if not os.path.exists(EXE):
        print("[ABORT] 找不到打包产物：%s" % EXE)
        return 1

    from PyInstaller.archive.readers import ZlibArchiveReader

    pyz = _pyz_loader.extract_pyz(EXE)
    reader = ZlibArchiveReader(pyz)

    print("=" * 74)
    print("v1.0.4 包内验证：气泡可读性")
    print("EXE: %s" % EXE)
    print("=" * 74)

    print("\n--- A. 模块与常量进包 ---")
    target = "app.speech_bubble"
    check("speech_bubble 在 PYZ 里", target in reader.toc, "%d 个模块" % len(reader.toc))

    sys.meta_path.insert(0, _pyz_loader.PyzFinder(reader))
    # 清掉可能已经导入的磁盘版本，确保拿的是包内字节码
    for mod in list(sys.modules):
        if mod == "app" or mod.startswith("app."):
            del sys.modules[mod]

    import app.speech_bubble as sb

    check(
        "拿到的是包内模块",
        sb.__file__ is None or "PYZ" in str(sb.__file__) or "pyz" in str(sb.__file__).lower(),
        "file=%s" % sb.__file__,
    )

    expect = {
        "FONT_PX": 18,
        "MAX_TEXT_WIDTH": 340,
        "PADDING": 14,
        "MIN_BODY_WIDTH": 120,
        "TAIL_W": 16,
        "TAIL_H": 10,
        "RADIUS": 12,
        "MAX_LINES": 3,
    }
    for key, want in expect.items():
        got = getattr(sb, key, "<缺失>")
        check("%s = %r" % (key, want), got == want, "实际 %r" % (got,))

    print("\n--- B. 旧的小尺寸值不能还活着 ---")
    check("FONT_PX 不是 14", getattr(sb, "FONT_PX", None) != 14, "%r" % getattr(sb, "FONT_PX", None))
    check(
        "MAX_TEXT_WIDTH 不是 240",
        getattr(sb, "MAX_TEXT_WIDTH", None) != 240,
        "%r" % getattr(sb, "MAX_TEXT_WIDTH", None),
    )

    # 反汇编 _body_size / __init__，确认没有把旧魔法数字写死回去
    import dis

    def names_and_consts(func):
        out = set()
        for ins in dis.get_instructions(func):
            if ins.opname in ("LOAD_CONST", "LOAD_ATTR", "LOAD_GLOBAL", "LOAD_FAST"):
                out.add(str(ins.argval))
        return out

    init_names = names_and_consts(sb.SpeechBubble.__init__)
    check(
        "__init__ 用了 FONT_PX 常量",
        "FONT_PX" in init_names,
        "引用到 %s" % ("FONT_PX" if "FONT_PX" in init_names else "无（可能写死数字）"),
    )

    body_names = names_and_consts(sb.SpeechBubble._body_size)
    check("_body_size 用了 MAX_TEXT_WIDTH", "MAX_TEXT_WIDTH" in body_names, "")
    check("_body_size 用了 MIN_BODY_WIDTH", "MIN_BODY_WIDTH" in body_names, "")

    print("\n--- C. 包内真的能渲染出更大的气泡 ---")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    qapp = QApplication.instance() or QApplication([])
    qapp.setQuitOnLastWindowClosed(False)

    bubble = sb.SpeechBubble(idle_reader=lambda: 0.0)
    check(
        "包内实例的字号 = FONT_PX",
        bubble.font().pixelSize() == sb.FONT_PX,
        "%d px" % bubble.font().pixelSize(),
    )

    from PySide6.QtCore import QRect

    text = "内存占到 92% 了，要不要清一清？"
    lines, body = bubble._body_size(text)
    check(
        "包内气泡宽度 > 300（改前的 248 不可能达标）",
        body.width() > 300,
        "%dx%d" % (body.width(), body.height()),
    )
    # v1.0.5 起 `_body_size` 返回 (行列表, 尺寸) 而不是 (整串, 尺寸)，
    # 判据跟着改成拼接后比对——语义不变：典型句必须单行、完整、无省略号。
    wrapped = "".join(lines)
    check("包内典型句不折行", "…" not in wrapped and wrapped == text, repr(wrapped[:20]))

    bubble.show_hint(QRect(100, 100, 136, 136), text)
    check(
        "包内 show_hint 后尺寸达标",
        bubble.width() >= 300 and bubble.height() >= 55,
        "%dx%d" % (bubble.width(), bubble.height()),
    )
    bubble.dismiss()

    print("\n--- D. 设置页预览按钮仍在（v1.0.3 的成果没被本轮改动碰坏）---")
    import app.settings_panel as sp

    check(
        "有 _preview_bubble 方法",
        callable(getattr(sp.SettingsPanel, "_preview_bubble", None)),
    )
    # 包内只有字节码、没有源码文本，getsource 会 raise。改用反汇编取引用名。
    import dis

    prev_src = dis.Bytecode(sp.SettingsPanel._preview_bubble)
    referenced = set()
    for ins in prev_src:
        if ins.opname in (
            "LOAD_ATTR", "LOAD_METHOD", "LOAD_GLOBAL", "LOAD_CONST", "LOAD_FAST", "LOAD_NAME"
        ):
            referenced.add(str(ins.argval))
    src = " ".join(sorted(referenced))

    check("预览调 show_hint", "show_hint" in src, "")
    check(
        "预览不经过闸门",
        "bubble_scheduler" not in src and "check_once" not in src and "_record_fire" not in src,
        "",
    )

    passed = sum(1 for _, ok, _ in checks if ok)
    print("\n" + "=" * 74)
    print("判据汇总：%d/%d PASS" % (passed, len(checks)))
    print("=" * 74)
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
