"""包内验证 v1.0.2 UI 改动是否真的进了 EXE。

这一轮改的全是界面，而界面最容易"源码改了、包里还是旧的"——因为
``app/ui_theme.py`` 是个新模块，PyInstaller 靠 import 图发现它；只要哪个
面板的 import 写错，源码测试仍会绿（测试从源码树 import），而用户手里的
EXE 会在启动时崩。所以必须直接读包里的字节码验证。

判据分三类：

**A. 新模块进包**
- ``app.ui_theme`` 在 PYZ 里；刻度值就是定稿值（22px / #5F5E5A / 雅黑 UI）。
  取值也验，是因为"进了包"不代表"进的是这一版"。

**B. 各面板真的用了它**
- 7 个面板都 import 了 ui_theme，且**不再残留** ``color: #777;`` /
  ``color: #888780;`` 这种手写不达标灰。残留＝漏改，用户看到的还是虚的。

**C. 启动路径上真的设了字体**
- ``main._apply_ui_font`` 存在、被 ``main()`` 调用、且函数体里确实走
  ``pick_font_family`` + ``setFont``。少任何一环，全局字体就是"写了没生效"。

**D. 装的是这一版**
- CHANGELOG 顶部 = v1.0.2（build.ps1 从它取版本号，对不上说明包是旧的）。
"""
from __future__ import annotations

import importlib
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tools._pyz_loader import PyzFinder, extract_pyz  # noqa: E402

EXE = os.path.join("dist", "AI-Desktop-Pet", "AI-Desktop-Pet.exe")
checks: list[tuple[str, bool, str]] = []

# 这一轮改过的面板：全部必须 import ui_theme
CONVERTED = (
    "app.memory_panel",
    "app.audit_panel",
    "app.project_panel",
    "app.task_panel",
    "app.card_panel",
    "app.first_run",
    "app.chat_panel",
    "app.settings_panel",
)

# 明确修掉的不达标灰；包里若还有手写的，说明某处漏改
STALE_GRAYS = ("#777;", "#777777", "#888780", "#888;")


def check(label: str, ok: bool, detail: str = "") -> None:
    checks.append((label, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f" | {detail}" if detail else ""))


def iter_code(code):
    yield code
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            yield from iter_code(const)


def flat_consts(func):
    """展开所有常量（含元组/列表/字典里的，v0.94 与 v1.0.0 都踩过这个坑）。"""
    out = []

    def push(value):
        if isinstance(value, types.CodeType):
            return
        if isinstance(value, (tuple, list, set, frozenset)):
            for item in value:
                push(item)
            return
        if isinstance(value, dict):
            for key, item in value.items():
                push(key)
                push(item)
            return
        out.append(value)

    for c in iter_code(func.__code__):
        for const in c.co_consts:
            push(const)
    return out


def module_strings(module):
    """模块里所有字符串常量，用来找残留的手写样式。"""
    out = []
    for name in dir(module):
        obj = getattr(module, name)
        if isinstance(obj, types.FunctionType):
            out.extend(s for s in flat_consts(obj) if isinstance(s, str))
        elif isinstance(obj, type) and obj.__module__ == module.__name__:
            for attr in vars(obj).values():
                fn = attr
                if isinstance(fn, (staticmethod, classmethod)):
                    fn = fn.__func__
                if isinstance(fn, types.FunctionType):
                    out.extend(s for s in flat_consts(fn) if isinstance(s, str))
    return out


def main() -> int:
    if not os.path.exists(EXE):
        print(f"找不到 EXE：{EXE}")
        return 2

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PyInstaller.archive.readers import ZlibArchiveReader

    pyz = extract_pyz(EXE)
    reader = ZlibArchiveReader(pyz)
    sys.meta_path.insert(0, PyzFinder(reader))

    # ---- A. 新模块进包，且刻度是定稿值 ----
    try:
        theme = importlib.import_module("app.ui_theme")
        check("ui_theme 来自包内", "<pyz>" in (theme.__file__ or ""), theme.__file__ or "")
        check("CONTROL_HEIGHT = 22", theme.CONTROL_HEIGHT == 22,
              "实际 %r" % theme.CONTROL_HEIGHT)
        check("TEXT_MUTED = #5F5E5A", theme.TEXT_MUTED == "#5F5E5A",
              "实际 %r" % theme.TEXT_MUTED)
        check("字体栈首项 = Microsoft YaHei UI",
              theme.FONT_FAMILY_STACK[0] == "Microsoft YaHei UI",
              theme.FONT_FAMILY_STACK[0])
        check("字号仍只有 20/9/8（没偷偷加新档）",
              {theme.FONT_TITLE, theme.FONT_BODY, theme.FONT_SMALL} == {20, 9, 8})
    except Exception as exc:  # noqa: BLE001
        check("ui_theme 进包检查", False, f"{type(exc).__name__}: {exc}")
        theme = None

    # ---- B. 各面板都用了它，且没残留手写灰 ----
    for name in CONVERTED:
        try:
            module = importlib.import_module(name)
            check(f"{name} 在包里", "<pyz>" in (module.__file__ or ""),
                  module.__file__ or "")
            used = getattr(module, "ui_theme", None) is not None
            check(f"{name} 引用了 ui_theme", used)
            if used:
                stale = [
                    s for s in module_strings(module)
                    if any(g in s for g in STALE_GRAYS)
                    and "background" not in s.lower()
                ]
                check(f"{name} 无残留不达标灰", not stale,
                      "; ".join(stale[:3]) if stale else "")
        except Exception as exc:  # noqa: BLE001
            check(f"{name} 检查", False, f"{type(exc).__name__}: {exc}")

    # ---- C. 启动路径真的设了全局字体 ----
    try:
        product_main = importlib.import_module("main")
        fn = getattr(product_main, "_apply_ui_font", None)
        check("main._apply_ui_font 在包里", fn is not None)
        if fn is not None:
            names = set()
            for c in iter_code(fn.__code__):
                names.update(c.co_names)
            check("_apply_ui_font 走 pick_font_family", "pick_font_family" in names,
                  str(sorted(n for n in names if "font" in n.lower())))
            check("_apply_ui_font 调 setFont", "setFont" in names)

        main_fn = getattr(product_main, "main", None)
        check("main() 在包里", main_fn is not None)
        if main_fn is not None:
            main_names = set()
            for c in iter_code(main_fn.__code__):
                main_names.update(c.co_names)
            check("main() 里真的调了 _apply_ui_font",
                  "_apply_ui_font" in main_names,
                  str(sorted(n for n in main_names if "font" in n.lower())))
    except Exception as exc:  # noqa: BLE001
        check("全局字体启动路径检查", False, f"{type(exc).__name__}: {exc}")

    # ---- D. 装的是这一版 ----
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        text = open(os.path.join(root, "CHANGELOG.md"), "r", encoding="utf-8").read()
        first = next((ln for ln in text.splitlines() if ln.startswith("## v")), "")

        # 判据写成「不早于 v1.0.2」而不是「等于 v1.0.2」：本脚本验的是
        # v1.0.2 的 UI 改动还在不在，后续升到 v1.0.3 不代表它退化了。
        def _version_tuple(raw):
            found = ""
            for chunk in str(raw).replace("##", " ").split():
                if chunk and chunk[0].isdigit():
                    found = chunk
                    break
            parts = []
            for piece in found.split("."):
                digits = "".join(ch for ch in piece if ch.isdigit())
                parts.append(int(digits) if digits else 0)
            return tuple(parts + [0] * (3 - len(parts)))

        actual = _version_tuple(first)
        check(
            "CHANGELOG 顶部版本不早于 v1.0.2",
            actual >= _version_tuple("1.0.2"),
            first.strip(),
        )
    except Exception as exc:  # noqa: BLE001
        check("CHANGELOG 版本检查", False, f"{type(exc).__name__}: {exc}")

    # ---- 汇总 ----
    passed = sum(1 for _, ok, _ in checks if ok)
    total = len(checks)
    print("=" * 60)
    print(f"判据汇总：{passed}/{total} PASS")
    if passed == total:
        print("全通过：UI 刻度已进包，各面板已切换，全局字体在启动路径上")
        return 0
    print("未通过项：")
    for label, ok, detail in checks:
        if not ok:
            print(f"  - {label} | {detail}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
