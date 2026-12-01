"""包内字节码级验证 v0.92.x 六项修复 + SSRF 回归修复真的进了 EXE。

源码对不代表 PyInstaller 打出来的包对（spec excludes / 依赖漏打都踩过）。
这里从 EXE 解出 PYZ，直接 extract 出模块的 code object，递归收集 co_names /
co_consts 的字符串，检查每个修复的标志性符号确实编进了包内字节码；
同时用 MetaPathFinder 真 import 一遍，确认模块在包内可加载。

判据（全过才算通过）：
1. 六个改动模块都能从包内 import
2. web_tools 有 _PinnedCertAdapter / _mount_pinned_https_adapter，
   建池与代理路径都注入 assert_hostname，且不依赖 requests-toolbelt
3. file_index 用 executemany 批量清失效索引
4. ui_actions 有查找已有窗口的逻辑
5. capabilities 合并 _FILE_OPS_ACTIONS | _CREATE_DOC_ACTIONS
6. document_creator 有撤销/篡改防护
7. mcp_client 有 cancel/关闭资源逻辑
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


def code_strings(code: types.CodeType) -> set[str]:
    """递归收集一个 code object 及其嵌套函数里的所有符号名与字符串常量。"""
    out: set[str] = set()
    out.update(code.co_names)
    for c in code.co_consts:
        if isinstance(c, str):
            out.add(c)
        elif isinstance(c, types.CodeType):
            out.update(code_strings(c))
    return out


def main() -> int:
    if not os.path.exists(EXE):
        print(f"找不到 EXE：{EXE}")
        return 2

    from PyInstaller.archive.readers import ZlibArchiveReader
    pyz = extract_pyz(EXE)
    reader = ZlibArchiveReader(pyz)
    sys.meta_path.insert(0, PyzFinder(reader))

    names = ["app.web_tools", "app.file_index", "app.ui_actions",
             "app.capabilities", "app.document_creator", "app.mcp_client"]

    print("\n== 0. 模块来源（真 import）==")
    loaded: dict[str, set[str]] = {}
    for name in names:
        try:
            mod = importlib.import_module(name)
            ok = "<pyz>" in (mod.__file__ or "")
            check(f"包内可加载 {name}", ok, mod.__file__ or "")
            loaded[name] = code_strings(reader.extract(name))
        except Exception as exc:  # noqa: BLE001
            check(f"包内可加载 {name}", False, f"{type(exc).__name__}: {exc}")
            loaded[name] = set()

    if "app.web_tools" in loaded:
        print("\n== 1. web_tools SSRF 修复（v0.92.1 回归）==")
        s = loaded["app.web_tools"]
        check("有 _PinnedCertAdapter", "_PinnedCertAdapter" in s)
        check("有 _mount_pinned_https_adapter", "_mount_pinned_https_adapter" in s)
        check("建池注入 assert_hostname",
              "assert_hostname" in s and "init_poolmanager" in s)
        check("代理注入 assert_hostname",
              "proxy_manager_for" in s and "assert_hostname" in s)
        check("不依赖 requests-toolbelt",
              "requests_toolbelt" not in s and "HostHeaderSSLAdapter" not in s)

    if "app.file_index" in loaded:
        print("\n== 2. file_index 全文检索批量清理 ==")
        check("用 executemany 批量清失效索引", "executemany" in loaded["app.file_index"])

    if "app.ui_actions" in loaded:
        print("\n== 3. ui_actions 窗口唯一性 ==")
        s = loaded["app.ui_actions"]
        check("有 _find_window_by_title 唯一性实现",
              "_find_window_by_title" in s and "_window_fingerprint" in s)

    if "app.capabilities" in loaded:
        print("\n== 4. capabilities 文档权限闸 ==")
        s = loaded["app.capabilities"]
        check("合并 _FILE_OPS_ACTIONS 与 _CREATE_DOC_ACTIONS",
              "_FILE_OPS_ACTIONS" in s and "_CREATE_DOC_ACTIONS" in s)

    if "app.document_creator" in loaded:
        print("\n== 5. document_creator 撤销防护 ==")
        s = loaded["app.document_creator"]
        lowered = {x.lower() for x in s}
        check("有撤销 + verify 篡改校验",
              "undo" in lowered and "verify" in lowered
              and any("篡改" in x for x in s))

    if "app.mcp_client" in loaded:
        print("\n== 6. mcp_client 资源释放 ==")
        s = loaded["app.mcp_client"]
        check("有 cancel + close 资源逻辑",
              "cancel" in s and "close" in s and "close_all" in s)

    passed = sum(1 for _, ok, _ in checks if ok)
    print("\n" + "=" * 60)
    print(f"结果：{passed}/{len(checks)} 通过")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
