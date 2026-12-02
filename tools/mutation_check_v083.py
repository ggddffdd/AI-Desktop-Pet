"""v0.83.0 变异测试：改坏 MCP 客户端/桥的关键判据，验证测试确实会红（改坏必红）。

铁律：变异脚本必须自动还原源码（先备份原文到内存，finally 写回），绝不用 git restore。
每个变异点选「直接击穿单一断言、无 fallback」的落点，避免改坏后仍绿。

用法：python tools/mutation_check_v083.py
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

# (文件, 原文, 改坏文, 预期失败的测试节点)
MUTATIONS = [
    # 1. 命名空间前缀改写 → parse_qualified 全错
    ("app/mcp_client.py", 'TOOL_PREFIX = "mcp__"', 'TOOL_PREFIX = "xxx__"',
     "tests/test_mcp_client.py::McpNamespaceTests::test_qualified_roundtrip"),
    # 2. parse_qualified 直接 return None → 所有 MCP 名解析失败
    ("app/mcp_client.py", "    if not isinstance(name, str) or not name.startswith(TOOL_PREFIX):\n        return None",
     "    if True:\n        return None",
     "tests/test_mcp_client.py::McpNamespaceTests::test_qualified_roundtrip"),
    # 3. additionalProperties 放开 → schema 收口判据红
    ("app/mcp_client.py", '"additionalProperties": False,', '"additionalProperties": True,',
     "tests/test_mcp_client.py::McpSchemaTests::test_sanitize_adds_prefix_and_closes_schema"),
    # 4. 高风险判据改成 low → 逐项确认判据红
    ("app/mcp_bridge.py", 'risk="high",           # 全部逐项确认（大哥拍板），auto 档不豁免',
     'risk="low",            # MUTATION',
     "tests/test_mcp_client.py::McpBridgeTests::test_enable_registers_high_risk_action"),
    # 5. is_mcp_tool 前缀判断反转 → 判据红
    ("app/mcp_bridge.py", 'return isinstance(name, str) and name.startswith(mcp_client.TOOL_PREFIX)',
     'return False  # MUTATION',
     "tests/test_mcp_client.py::McpBridgeTests::test_is_mcp_tool"),
    # 6. 默认 enabled 改成 True → 默认关闭判据红
    # ⚠️ 别把锚写成 `"mcp": {\n "enabled": False,\n "servers": {},` 一整块：
    # v0.86.0 在 `"servers": {}` 后面补了会话复用的一串注释，块状锚就对不上了
    # （0 命中 → SKIP）。这里只锚 `enabled` 那一行 + 它的缩进，唯一且不随注释漂移。
    ("app/config.py", '"mcp": {\n        "enabled": False,',
     '"mcp": {\n        "enabled": True,',
     "tests/test_mcp_client.py::McpConfigTests::test_default_disabled"),
    # 7. 工具名前缀在 sanitize 里不加 → 工具 schema 判据红
    ("app/mcp_client.py", '"name": qualified_name(server, name),', '"name": name,  # MUTATION',
     "tests/test_mcp_client.py::McpSchemaTests::test_sanitize_adds_prefix_and_closes_schema"),
    # 8. high_risk_names 不并入动态注册表 → trust 判据红
    ("app/capabilities.py", "        try:\n            if _REGISTRY.get(name).high_risk:\n                names.add(name)\n        except ValueError:\n            continue",
     "        pass  # MUTATION",
     "tests/test_mcp_client.py::McpBridgeTests::test_high_risk_names_includes_registry_only_tool"),
    # 9. 确认框可读名改坏（退回内部名）→ 不暴露内部工具名判据红
    ("app/mcp_bridge.py",
     '    parsed = mcp_client.parse_qualified(name)\n    if parsed:\n        server, tool = parsed\n        return f"{server}.{tool}"\n    return str(name)',
     '    parsed = mcp_client.parse_qualified(name)\n    if False:  # MUTATION\n        server, tool = parsed\n        return f"{server}.{tool}"\n    return str(name)',
     "tests/test_mcp_client.py::McpNamespaceTests::test_display_name_for_confirm_label"),
    # 10. HTTP 超时的会话堆积提示整体短路 → 「不谎报成瞬时网络故障」判据红
    ("app/mcp_client.py",
     '    if not (isinstance(value, dict) and value.get("timeout")):\n        return value',
     '    return value  # MUTATION',
     "tests/test_mcp_client.py::McpHttpTimeoutHintTests::test_streamable_http_timeout_annotated"),
]


def run_one(idx, rel, old, new, test_node):
    path = os.path.join(ROOT, rel)
    with open(path, "r", encoding="utf-8") as f:
        original = f.read()
    if old not in original:
        print(f"  [{idx}] SKIP-LOCATE {rel}: 原文未找到（可能已被其他变异/重构改动）")
        return None
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(original.replace(old, new, 1))
        proc = subprocess.run(
            [PY, "-m", "pytest", test_node, "-q", "--no-header"],
            cwd=ROOT, capture_output=True, text=True, timeout=120,
        )
        red = proc.returncode != 0
        print(f"  [{idx}] {'RED OK' if red else 'STILL GREEN !!!'} {rel} -> {test_node}")
        if not red:
            print("      " + (proc.stdout or proc.stderr)[-500:])
        return red
    finally:
        with open(path, "w", encoding="utf-8") as f:
            f.write(original)


def main():
    print(f"=== v0.83.0 变异测试：{len(MUTATIONS)} 个点 ===")
    results = []
    for i, (rel, old, new, node) in enumerate(MUTATIONS, 1):
        results.append(run_one(i, rel, old, new, node))
    valid = [r for r in results if r is not None]
    red = sum(1 for r in valid if r)
    print(f"\n=== 结果：{red}/{len(valid)} 改坏必红（{len(results)-len(valid)} 个定位跳过）===")
    return 0 if red == len(valid) and valid else 1


if __name__ == "__main__":
    sys.exit(main())
