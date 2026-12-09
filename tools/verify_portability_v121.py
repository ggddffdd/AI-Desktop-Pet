"""v1.0.21 包内验证：三条修复真从包内字节码加载并真调用。

- app_catalog._basename_any：从包内 PYZ 导入，真调两种分隔符
- proc_snapshot：从包内 PYZ 导入，真调 available()/snapshot() 契约
- main._log_swallowed：main 是入口脚本在 CArchive 不在 PYZ，用 dis 读
  字节码确认它真调用了 inspect.currentframe / f_lineno（写死行号的旧版本
  没有这两个属性名）
"""
import dis
import marshal
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXE = ROOT / "dist" / "AI-Desktop-Pet" / "AI-Desktop-Pet.exe"
sys.path.insert(0, str(ROOT / "tools"))

import _pyz_loader  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(("  [OK] " if cond else "  [FAIL] ") + name + ((" — " + detail) if detail else ""))
    if not cond:
        failures.append(name)


def main():
    assert EXE.exists(), "包内 EXE 不存在，先打包"
    tmp = tempfile.mkdtemp(prefix="verify_p3_")
    os.environ["PET_JOURNAL_DIR"] = tmp

    from PyInstaller.archive.readers import ZlibArchiveReader, CArchiveReader
    pyz_path = _pyz_loader.extract_pyz(str(EXE))
    sys.meta_path.insert(0, _pyz_loader.PyzFinder(ZlibArchiveReader(pyz_path)))

    print("=== 一、app_catalog._basename_any（包内真调用）===")
    import importlib
    cat = importlib.import_module("app.app_catalog")
    for raw in (r"D:\apps\扣子.exe", "D:/apps/扣子.exe"):
        check("剥 %r" % raw, cat._basename_any(raw) == "扣子.exe",
              "得 %r" % cat._basename_any(raw))
    src = cat.__file__ or ""
    check("包内路径来自 PYZ", "pyz" in str(src).lower() or "PYZ" in str(src), src)

    print("=== 二、proc_snapshot（包内真调用）===")
    snap = importlib.import_module("app.proc_snapshot")
    check("available() 可用", snap.available() is True)
    real = snap.snapshot()
    check("snapshot() 返回真进程", isinstance(real, dict) and len(real) > 30,
          "进程数 %d" % (len(real) if isinstance(real, dict) else -1))

    print("=== 三、main._log_swallowed（CArchive 字节码）===")
    arc = CArchiveReader(str(EXE))
    blob = arc.extract("main")
    code = None
    for off in range(0, min(len(blob), 64)):
        try:
            cand = marshal.loads(blob[off:])
            if isinstance(cand, type(compile("", "", "exec"))):
                code = cand
                break
        except Exception:
            continue
    assert code is not None, "无法从 CArchive 解出 main 的 code object"
    names = set()
    consts = set()

    def walk(co):
        names.update(co.co_names)
        for c in co.co_consts:
            if isinstance(c, str):
                consts.add(c)
            elif hasattr(c, "co_names"):
                walk(c)

    walk(code)
    check("main 字节码引用 currentframe", "currentframe" in names)
    check("main 字节码引用 f_lineno", "f_lineno" in names)
    # 正证据：标签用 "%s:%d %s" 现场拼。负向搜 "main.py:228" 会被
    # docstring 里解释历史 bug 的文字误伤，改成确认动态格式串确实在字节码里。
    check("包内 _log_swallowed 用动态格式串拼标签",
          "%s:%d %s" in consts,
          "格式串常量 %s" % [c for c in consts if "%s" in c and "%d" in c][:3])

    print("=" * 56)
    if failures:
        print("包内验证失败：%s" % failures)
        return 1
    print("包内验证全通过（PYZ 真调用 + CArchive 字节码核对）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
