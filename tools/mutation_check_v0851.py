# -*- coding: utf-8 -*-
"""v0.85.1 变异测试：改坏必红，验证 MCP 降级路径与 HTTP 超时注解的判据有效。

本次修复（EXE 启动崩溃）核心是两处：
  1. app/mcp_client.py 的 _SDK_IMPORT_ERROR f-string 用了未定义名 `exc`（应为 `_exc`），
     一旦 SDK 导入失败，这个 NameError 会掩盖真正的 ModuleNotFoundError。
  2. packaging/AI-Desktop-Pet.spec 的 excludes 里残留 jsonschema（与 hiddenimports 冲突，
     excludes 优先，把 mcp SDK 的运行时依赖从 EXE 里剥掉了）。

变异点只针对可在单元测试里验证的判据（spec 是打包配置，靠打包后实测验证）：
  点1：`_exc` 改回未定义名 `exc` → 降级测试必须红（这正是修复前的 bug）。
  点2：HTTP 传输判断改坏（不再认 streamable-http/sse）→ 超时注解测试必须红。
  点3：去掉 timeout 前置检查 → 非 timeout 错误被误注解 → 对应测试必须红。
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
