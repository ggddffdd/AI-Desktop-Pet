# -*- coding: utf-8 -*-
"""v1.0.19 包内验证：日志隔离在打包后仍然成立。

`main` 是入口脚本，PyInstaller 把它编进 EXE 的 CArchive（**不在 PYZ 里**），
所以 tools/_pyz_loader.py 取不到它（实测 ModuleNotFoundError: No module named 'main'）。
本脚本改为直接从 CArchive 取 main 的字节码。

验证四件事（真读字节码 / 真执行 code object，不是查字符串）：
1. 包内 main 的**模块级**已无 FileHandler / addHandler —— 污染源在包里也真被拔掉
2. 包内 `_install_swallow_log_handler` 函数体里仍含 FileHandler / addHandler / 幂等检查
3. 包内 `main()` 函数体里**真调用**了 `_install_swallow_log_handler`
4. 真执行包内 install 函数：挂 1 个 handler、发告警真写进**临时目录**的 app.log
   （把 _BASE 指向临时目录，绝不碰真实 dist 的 app.log）

另：从 zip 里真读 CHANGELOG 确认版本 = v1.0.19。
"""
from __future__ import annotations

import marshal
import pathlib
import sys
import tempfile
import types
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
EXE = ROOT / "dist" / "AI-Desktop-Pet" / "AI-Desktop-Pet.exe"
ZIP = ROOT / "dist" / "AI-Desktop-Pet-1.0.19-win64.zip"


def load_main_code():
    from PyInstaller.archive.readers import CArchiveReader

    car = CArchiveReader(str(EXE))
    data = car.extract("main")
    try:
        return marshal.loads(data)
    except Exception:
        return marshal.loads(data[16:])


def walk(code):
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            yield const
            yield from walk(const)


def main():
    if not EXE.exists():
        print(f"FAIL: EXE 不存在 {EXE}")
        return 1
    print(f"EXE: {EXE}  ({EXE.stat().st_size} 字节)")

    failures = 0
    code = load_main_code()
    funcs = {c.co_name: c for c in walk(code)}

    print("\n=== 1. 模块级已无 FileHandler / addHandler ===")
    mod_has_fh = "FileHandler" in code.co_names
    mod_has_add = "addHandler" in code.co_names
    print(f"  模块级 co_names 含 FileHandler: {mod_has_fh}（应为 False）")
    print(f"  模块级 co_names 含 addHandler: {mod_has_add}（应为 False）")
    if mod_has_fh or mod_has_add:
        print("  FAIL: 包内模块级仍在装 handler —— 污染没修进包")
        failures += 1

    holders = [c.co_name for c in walk(code) if "FileHandler" in c.co_names]
    print(f"  包内含 FileHandler 的函数: {holders}（应只有 _install_swallow_log_handler）")
    if holders != ["_install_swallow_log_handler"]:
        print("  FAIL: FileHandler 出现位置不符合预期")
        failures += 1

    print("\n=== 2. install 函数体完整 ===")
    f = funcs.get("_install_swallow_log_handler")
    if f is None:
        print("  FAIL: 包内没有 _install_swallow_log_handler")
        failures += 1
    else:
        for token in ("FileHandler", "addHandler", "handlers"):
            present = token in f.co_names
            print(f"  {'OK  ' if present else 'FAIL'} 含 {token}: {present}")
            if not present:
                failures += 1

    print("\n=== 3. main() 真调用 install ===")
    m = funcs.get("main")
    if m is None:
        print("  FAIL: 包内没有 main 函数")
        failures += 1
    else:
        called = "_install_swallow_log_handler" in m.co_names
        print(f"  {'OK  ' if called else 'FAIL'} main() 内调用 _install_swallow_log_handler: {called}")
        if not called:
            failures += 1

    print("\n=== 4. 真执行包内 install（写临时目录）===")
    if f is not None:
        import logging
        import os

        tmp = tempfile.mkdtemp(prefix="pet_pkg_log_")
        log = pathlib.Path(tmp) / "app.log"
        logger = logging.getLogger("pet_pkg_probe")
        logger.setLevel(logging.WARNING)
        logger.propagate = False

        # 用包内函数的 code object + 我们自己的 globals（_BASE 指临时目录）
        g = {
            "_logging": logging,
            "_swallow_logger": logger,
            "_BASE": tmp,
            "os": os,
        }
        fn = types.FunctionType(f, g)
        ok1 = fn()
        n1 = len(logger.handlers)
        ok2 = fn()
        n2 = len(logger.handlers)

        before = log.stat().st_size if log.exists() else 0
        logger.warning("PKG-PROBE")
        grew = (log.stat().st_size if log.exists() else 0) - before

        for label, passed, actual in [
            ("首次挂载返回 True", ok1 is True, ok1),
            ("挂载后 1 个 handler", n1 == 1, n1),
            ("重复挂载返回 False", ok2 is False, ok2),
            ("重复挂载仍 1 个 handler", n2 == 1, n2),
            ("挂载后真写入", grew > 0, grew),
        ]:
            print(f"  {'OK  ' if passed else 'FAIL'} {label}（实测 {actual}）")
            if not passed:
                failures += 1
        print(f"  临时日志内容: {log.read_text(encoding='utf-8').strip()[:80] if log.exists() else '<无>'}")

    print("\n=== 5. zip 内 CHANGELOG 版本 ===")
    try:
        with zipfile.ZipFile(ZIP) as zf:
            names = [n for n in zf.namelist() if n.endswith("CHANGELOG.md")]
            if not names:
                print("  FAIL: zip 内没有 CHANGELOG.md")
                failures += 1
            else:
                text = zf.read(names[0]).decode("utf-8")
                first = next((ln for ln in text.splitlines() if ln.startswith("## v")), "")
                print(f"  {names[0]} -> {first}")
                if "v1.0.19" not in first:
                    print("  FAIL: 包内 CHANGELOG 顶部不是 v1.0.19")
                    failures += 1
    except Exception as exc:  # noqa: BLE001
        print(f"  FAIL: 读 zip 失败 {exc}")
        failures += 1

    print(f"\n=== 汇总：{'全部通过' if failures == 0 else f'{failures} 项失败'} ===")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
