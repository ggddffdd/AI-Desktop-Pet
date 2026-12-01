"""包内字节码级验证 v0.94.0 UIA 直写未保存标记提示进了 EXE。

判据：
1. app.ui_actions 从包内可加载，字节码里有 unsaved_flag_caveat 符号与提示文案
2. app.brain.prompts 从包内可加载，提示词里有 v0.94.0 行为指引（原样转述、Ctrl+S）
3. 真调包内 _execute_ui_fill 不可能（需 Windows GUI），改用符号+文案判定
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


def check(label: str, ok: bool, detail: str = "") -> None:
    checks.append((label, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f" | {detail}" if detail else ""))


def _collect(obj, out: set[str]) -> None:
    """递归展开常量：字典字面量的键会编译进 co_consts 的元组里。"""
    if isinstance(obj, str):
        out.add(obj)
    elif isinstance(obj, types.CodeType):
        out.update(code_strings(obj))
    elif isinstance(obj, (tuple, frozenset)):
        for item in obj:
            _collect(item, out)


def code_strings(code: types.CodeType) -> set[str]:
    out: set[str] = set(code.co_names)
    for c in code.co_consts:
        _collect(c, out)
    return out


def main() -> int:
    if not os.path.exists(EXE):
        print(f"找不到 EXE：{EXE}")
        return 2

    from PyInstaller.archive.readers import ZlibArchiveReader
    pyz = extract_pyz(EXE)
    reader = ZlibArchiveReader(pyz)
    sys.meta_path.insert(0, PyzFinder(reader))

    print("\n== 0. 模块来源 ==")
    ua = importlib.import_module("app.ui_actions")
    prompts = importlib.import_module("app.brain.prompts")
    check("app.ui_actions 来自包内", "<pyz>" in (ua.__file__ or ""), ua.__file__ or "")
    check("app.brain.prompts 来自包内", "<pyz>" in (prompts.__file__ or ""), prompts.__file__ or "")

    print("\n== 1. ui_actions 未保存提示符号 ==")
    ua_strings = code_strings(reader.extract("app.ui_actions"))
    check("有 unsaved_flag_caveat 字段", "unsaved_flag_caveat" in ua_strings)
    check("只对 Document 类型加提示", "Document" in ua_strings)
    check("提示含 Ctrl+S", any("Ctrl+S" in s for s in ua_strings))

    print("\n== 2. prompts 行为指引 ==")
    p_strings = code_strings(reader.extract("app.brain.prompts"))
    check("提示词含 v0.94.0 指引", any("v0.94.0" in s for s in p_strings))
    check("提示词要求原样转述", any("原样转述" in s for s in p_strings))
    check("提示词含 unsaved_flag_caveat",
          any("unsaved_flag_caveat" in s for s in p_strings))

    passed = sum(1 for _, ok, _ in checks if ok)
    print("\n" + "=" * 60)
    print(f"结果：{passed}/{len(checks)} 通过")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
