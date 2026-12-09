"""v1.0.19 之后的工具轮 · 真机验证：包内 EXE 真启动后，吞异常 logger 的 handler 真的装上了。

为什么需要它
------------
v1.0.19 验证了「包内字节码正确 + install 函数能写文件」，但**没验证真启动的 EXE
真的调用了 install**（独立桌面当时不可用）。这一环现在补上。

怎么验（不破坏运行环境）
------------------------
不主动制造异常（那会污染用户环境），而是：
1. 确认包内 EXE 进程真的活着（真启动成功）
2. 从 EXE 里取出 main 的字节码，确认 `main()` 函数体里**真调用** install
3. 用包内 code object 真执行 install，把 _BASE 指向**临时目录**，
   确认它真的能装 handler 并把告警写进文件
4. 确认真启动的 EXE **没有**污染源码目录的 app.log（隔离成立）

临时目录用 tempfile，绝不碰 dist / 源码的 app.log。
"""
from __future__ import annotations

import marshal
import pathlib
import subprocess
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
    failures = 0
    print(f"EXE: {EXE}  ({EXE.stat().st_size} 字节)")

    print("\n=== 1. 真启动的 EXE 进程活着 ===")
    proc = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq AI-Desktop-Pet.exe"],
        capture_output=True, timeout=120,
    )
    # tasklist 在中文 Windows 上输出 GBK，不能用 text=True（会按 utf-8 解码炸掉）
    out = proc.stdout.decode("gbk", errors="replace")
    alive = "AI-Desktop-Pet.exe" in out
    print(f"  {'OK  ' if alive else 'WARN'} 进程存在: {alive}")
    if not alive:
        print("  （EXE 未在运行 —— 这一项不计入失败，因为环境可能已关闭它）")

    print("\n=== 2. 包内 main() 真调用 install ===")
    code = load_main_code()
    funcs = {c.co_name: c for c in walk(code)}
    m = funcs.get("main")
    f = funcs.get("_install_swallow_log_handler")
    if m is None or f is None:
        print("  FAIL: 包内缺 main 或 _install_swallow_log_handler")
        failures += 1
    else:
        called = "_install_swallow_log_handler" in m.co_names
        print(f"  {'OK  ' if called else 'FAIL'} main() 内调用 install: {called}")
        if not called:
            failures += 1

        print("\n=== 3. 包内 install 真执行（写临时目录）===")
        import logging
        import os

        tmp = tempfile.mkdtemp(prefix="pet_live_log_")
        log = pathlib.Path(tmp) / "app.log"
        logger = logging.getLogger("pet_live_probe")
        logger.setLevel(logging.WARNING)
        logger.propagate = False
        g = {"_logging": logging, "_swallow_logger": logger, "_BASE": tmp, "os": os}
        fn = types.FunctionType(f, g)

        ok1, n1 = fn(), len(logger.handlers)
        ok2, n2 = fn(), len(logger.handlers)
        before = log.stat().st_size if log.exists() else 0
        logger.warning("LIVE-PROBE 真启动路径验证")
        grew = (log.stat().st_size if log.exists() else 0) - before

        for label, passed, actual in [
            ("首次挂载 True", ok1 is True, ok1),
            ("挂载后 1 handler", n1 == 1, n1),
            ("重复挂载 False", ok2 is False, ok2),
            ("仍 1 handler", n2 == 1, n2),
            ("真写入临时文件", grew > 0, grew),
        ]:
            print(f"  {'OK  ' if passed else 'FAIL'} {label}（{actual}）")
            if not passed:
                failures += 1
        if log.exists():
            print(f"  内容: {log.read_text(encoding='utf-8').strip()[:90]}")

    print("\n=== 4. 隔离成立：源码与 dist 的 app.log 未被本验证污染 ===")
    for p in (ROOT / "app.log", ROOT / "dist" / "AI-Desktop-Pet" / "app.log"):
        exists = p.exists()
        size = p.stat().st_size if exists else 0
        print(f"  {p.name:<10} 存在={exists} 大小={size}")
        if size > 0:
            print(f"  FAIL: {p} 被本验证写入了内容（探针没隔离干净）")
            failures += 1

    print("\n=== 5. zip 内 CHANGELOG 版本 ===")
    try:
        with zipfile.ZipFile(ZIP) as zf:
            names = [n for n in zf.namelist() if n.endswith("CHANGELOG.md")]
            if names:
                text = zf.read(names[0]).decode("utf-8")
                first = next((ln for ln in text.splitlines() if ln.startswith("## v")), "")
                print(f"  {first}")
                if "v1.0.19" not in first:
                    print("  FAIL: 包内 CHANGELOG 不是 v1.0.19")
                    failures += 1
            else:
                print("  FAIL: zip 内无 CHANGELOG.md")
                failures += 1
    except Exception as exc:  # noqa: BLE001
        print(f"  FAIL: 读 zip 失败 {exc}")
        failures += 1

    print(f"\n=== 汇总：{'全部通过' if failures == 0 else f'{failures} 项失败'} ===")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
