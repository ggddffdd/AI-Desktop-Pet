# -*- coding: utf-8 -*-
"""v0.85.1 起的 MCP 变异测试（v0.86.1 扩充至 11 点）：改坏必红，验证判据有效。

本脚本覆盖 MCP 客户端四条真机踩坑链上可单测的判据：
  v0.85.1：_exc 降级文案、HTTP 超时注解、_describe_exception 展开 ExceptionGroup
  v0.85.3：enable_mcp 先清空再发现（工具凭空消失）
  v0.86.0：会话复用开关、坏会话判定、关闭后池可重建、失败必有 error
  v0.86.1：errlog 按 server 分段（A 失败不得附上 B 的报错）

每次变异只针对「可在单元测试里验证」的判据；打包配置（spec excludes 等）靠打包后实测验证。
"""
import io
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PY = sys.executable
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# (文件, 原文, 改坏, 判据测试)
MUTATIONS = [
    # 点1：SDK 降级文案——把 _exc 改回未定义名 exc（修复前 bug 形态）
    ("app/mcp_client.py",
     '    _SDK_IMPORT_ERROR = f"{type(_exc).__name__}: {_exc}"  # type: ignore',
     '    _SDK_IMPORT_ERROR = f"{type(_exc).__name__}: {exc}"  # type: ignore  # MUTATION',
     "tests/test_mcp_client.py::McpSdkDegradeTests::test_degrade_records_real_error_not_nameerror"),
    # 点2：HTTP 传输判断——把 streamable-http/sse 改成 stdio（不再识别 HTTP）
    ("app/mcp_client.py",
     '    if str((spec or {}).get("transport") or "") not in ("streamable-http", "sse"):\n        return value',
     '    if str((spec or {}).get("transport") or "") not in ("stdio",):\n        return value  # MUTATION',
     "tests/test_mcp_client.py::McpHttpTimeoutHintTests::test_streamable_http_timeout_annotated"),
    # 点3：去掉 timeout 前置检查——非 timeout 错误也会被注解（误伤）
    ("app/mcp_client.py",
     '    if not (isinstance(value, dict) and value.get("timeout")):\n        return value',
     '    if False:  # MUTATION 去掉 timeout 前置\n        return value',
     "tests/test_mcp_client.py::McpHttpTimeoutHintTests::test_non_timeout_error_not_annotated"),
    # 点4：_describe_exception 不展开 ExceptionGroup 子异常——真因被吞（v0.85.1 真机踩坑）
    ("app/mcp_client.py",
     '    subs = getattr(exc, "exceptions", None)\n    if isinstance(subs, (list, tuple)) and subs:',
     '    subs = getattr(exc, "exceptions", None)\n    if False and isinstance(subs, (list, tuple)) and subs:  # MUTATION 不展开',
     "tests/test_mcp_client.py::McpExceptionDescriptionTests::test_exceptiongroup_expands_children"),
    # 点5：enable_mcp 先清空再发现（旧缺陷）——discover 失败时工具凭空消失
    ("app/mcp_bridge.py",
     '    specs = mcp_client.discover_tools(config, transport_factory=transport_factory)\n    if not mcp_client.sdk_available() and transport_factory is None:',
     '    unregister_mcp_tools()  # MUTATION 先清空\n    specs = mcp_client.discover_tools(config, transport_factory=transport_factory)\n    if not mcp_client.sdk_available() and transport_factory is None:',
     "tests/test_mcp_client.py::McpBridgeTests::test_discover_failure_keeps_existing_tools"),
    # 点6：会话复用开关失效（永远 True）——reuse_sessions=false 回退路径失效
    ("app/mcp_client.py",
     '    return bool(mcp_cfg.get("reuse_sessions", True))',
     '    return True  # MUTATION 忽略配置开关',
     "tests/test_mcp_client.py::McpSessionReuseTests::test_reuse_can_be_disabled"),
    # 点7：坏会话判定失效——断连的错误不再丢会话，永久复用死会话
    ("app/mcp_client.py",
     '    low = str(text or "").lower()\n    return any(marker in low for marker in _SESSION_LOST_MARKERS)',
     '    low = str(text or "").lower()\n    return False  # MUTATION 永不认为会话丢失',
     "tests/test_mcp_client.py::McpSessionReuseTests::test_session_lost_markers_detected"),
    # 点8：portal 关闭后不再重建（v0.86.0 自测抓到的「池永久关闭」真缺陷形态）
    ("app/mcp_client.py",
     '            if self._portal is None:\n                from anyio.from_thread import start_blocking_portal',
     '            if False and self._portal is None:  # MUTATION 关闭后不重建\n                from anyio.from_thread import start_blocking_portal',
     "tests/test_mcp_client.py::McpSessionReuseTests::test_pool_revives_after_close"),
    # 点9：调用失败时不再保证 error 非空（v0.86.0 E2E 抓到 err 为空串，用户看不到原因）
    ("app/mcp_client.py",
     '    if is_error:\n        reason = (text or "").strip()',
     '    if False:  # MUTATION 失败不给 error\n        reason = (text or "").strip()',
     "tests/test_mcp_client.py::McpDegradeTests::test_error_without_text_still_has_error"),
    # 点10：errlog 读取不再按 server 分段（v0.86.1 修的真缺陷形态：A 失败附上 B 的报错）
    ("app/mcp_client.py",
     "        section = _extract_server_section(data, server)\n        if not section:\n            return \"\"",
     "        section = data  # MUTATION 退化成读整个共用文件\n        if not section:\n            return \"\"",
     "tests/test_mcp_client.py::McpStderrIsolationTests::test_tail_reads_only_target_server"),
    # 点11：分段切分不认 server 名（一律回最后一段——等价于「谁最后写谁是自己的」）
    ("app/mcp_client.py",
     '    want = _server_mark(server).strip()',
     '    want = marks[-1].group(0).strip()  # MUTATION 不认 server 名，恒取最后一段',
     "tests/test_mcp_client.py::McpStderrIsolationTests::test_extract_picks_own_section"),
]


def run_test(node):
    proc = subprocess.run(
        [PY, "-m", "pytest", node, "-q", "--no-header"],
        cwd=ROOT, capture_output=True, text=True, timeout=120,
    )
    return proc.returncode


def main():
    passed = 0
    for index, (relpath, original, mutated, test_node) in enumerate(MUTATIONS, 1):
        path = os.path.join(ROOT, relpath)
        with io.open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        if original not in source:
            print(f"[SKIP] 变异点 {index}：原文未找到（可能已移位）— {relpath}")
            continue
        # 改坏
        with io.open(path, "w", encoding="utf-8") as handle:
            handle.write(source.replace(original, mutated, 1))
        try:
            rc = run_test(test_node)
            # 期望：改坏后测试必须失败（rc != 0）
            if rc != 0:
                print(f"[OK] 变异点 {index}：改坏必红 ✓ — {test_node}")
                passed += 1
            else:
                print(f"[FAIL] 变异点 {index}：改坏仍绿 ✗ — {test_node}")
        finally:
            # 还原：写回原文（绝不用 git restore）
            with io.open(path, "w", encoding="utf-8") as handle:
                handle.write(source)
    print(f"\n结果：{passed}/{len(MUTATIONS)} 变异点改坏必红")
    return 0 if passed == len(MUTATIONS) else 1


if __name__ == "__main__":
    sys.exit(main())
