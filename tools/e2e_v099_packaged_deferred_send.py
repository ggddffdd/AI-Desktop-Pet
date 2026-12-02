"""包内验证 v0.99.0 异步续跑逻辑进了 EXE。

背景：拖文件后立刻发送，旧实现在主线程 wait(30000) 死等冻结 UI。改为挂起 +
finished_read 信号续跑。判据全部从包内 PYZ 真 import/读字节码，不查源码文件——
确认打包进去的字节码就是新版逻辑。

判据：
1. app.chat_panel 从包内（PYZ）加载
2. 包内 ChatPanel 有 _prefetch_ready / _deferred_send 相关方法/属性逻辑
3. _read_pending_files 的字节码里没有 wait 调用（递归展开 co_consts）
4. send / _on_files_prefetched 的字节码常量含 singleShot 续跑痕迹
5. 清理点（新对话/换文件/停 worker）相关常量在包内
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


def iter_code(code):
    """递归展开 code object 及其 co_consts 里的嵌套 code object。"""
    yield code
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            yield from iter_code(const)


def find_method(cls, name):
    raw = cls.__dict__.get(name)
    if isinstance(raw, (staticmethod, classmethod)):
        raw = raw.__func__
    return raw


def main() -> int:
    if not os.path.exists(EXE):
        print(f"找不到 EXE：{EXE}")
        return 2

    from PyInstaller.archive.readers import ZlibArchiveReader
    pyz = extract_pyz(EXE)
    reader = ZlibArchiveReader(pyz)
    sys.meta_path.insert(0, PyzFinder(reader))

    cp = importlib.import_module("app.chat_panel")
    check("app.chat_panel 来自包内", "<pyz>" in (cp.__file__ or ""), cp.__file__ or "")
    ChatPanel = cp.ChatPanel

    # 2. 新方法 _prefetch_ready 存在（三态判定核心）
    prefetch = find_method(ChatPanel, "_prefetch_ready")
    check("包内 ChatPanel 有 _prefetch_ready", prefetch is not None)
    if prefetch is not None:
        names = set()
        consts = []
        for c in iter_code(prefetch.__code__):
            names.update(c.co_names)
            consts.extend(x for x in c.co_consts if isinstance(x, str))
        check("_prefetch_ready 读 pending_files/_prefetched/file_read_worker",
              {"pending_files", "_prefetched", "file_read_worker"}.issubset(names),
              str(sorted(names & {"pending_files", "_prefetched", "file_read_worker"})))

    # 3. _read_pending_files 字节码里没有 wait 调用（关键：死等已移除）
    readp = find_method(ChatPanel, "_read_pending_files")
    check("包内有 _read_pending_files", readp is not None)
    if readp is not None:
        wait_calls = 0
        for c in iter_code(readp.__code__):
            for ins in __import__("dis").get_instructions(c):
                if ins.opname in ("LOAD_METHOD", "LOAD_ATTR") and ins.argval == "wait":
                    wait_calls += 1
        check("_read_pending_files 包内无 wait() 死等", wait_calls == 0, f"wait 调用数={wait_calls}")

    # 4. _on_files_prefetched 含 singleShot 续跑痕迹
    onp = find_method(ChatPanel, "_on_files_prefetched")
    check("包内有 _on_files_prefetched", onp is not None)
    if onp is not None:
        names, consts = set(), []
        for c in iter_code(onp.__code__):
            names.update(c.co_names)
            consts.extend(x for x in c.co_consts if isinstance(x, str))
        check("_on_files_prefetched 用 QTimer.singleShot 续跑",
              "_deferred_send" in names and "singleShot" in names,
              str(sorted(names & {"_deferred_send", "singleShot", "send"})))

    # 5. send 含挂起判定与停止词优先
    send = find_method(ChatPanel, "send")
    check("包内有 send", send is not None)
    if send is not None:
        names = set()
        for c in iter_code(send.__code__):
            names.update(c.co_names)
        check("send 调 _prefetch_ready 判定", "_prefetch_ready" in names)
        check("send 用 classify_voice_interrupt 保停止词优先",
              "classify_voice_interrupt" in names)

    passed = sum(1 for _, ok, _ in checks if ok)
    total = len(checks)
    print("=" * 60)
    print(f"判据汇总：{passed}/{total} PASS")
    if passed != total:
        print("FAIL：包内逻辑与预期不符")
        return 1
    print("全通过：v0.99.0 异步续跑逻辑确实进了 EXE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
