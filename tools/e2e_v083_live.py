"""v0.83.0 真机 E2E：用真实 MCP stdio server 跑通发现→动态挂载→确认闸门→调用。

不是 mock：mcp_client 走真 SDK（stdio_client + ClientSession），只是 server 是本仓库的
tools/_mcp_probe_server.py（一个真实实现了 MCP 协议的最小 server）。

用法：python tools/e2e_v083_live.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import capabilities, mcp_bridge, mcp_client  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "_mcp_probe_server.py")


def main():
    passed = 0
    failed = 0

    def check(label, cond, detail=""):
        nonlocal passed, failed
        if cond:
            passed += 1
            print(f"  PASS {label}" + (f" | {detail}" if detail else ""))
        else:
            failed += 1
            print(f"  FAIL {label} | {detail}")

    print("=== 1. SDK 可用性 ===")
    check("mcp SDK 可用", mcp_client.sdk_available(), mcp_client.sdk_status())

    cfg = {"mcp": {"enabled": True, "servers": {
        "probe": {"transport": "stdio", "command": sys.executable,
                  "args": [SERVER], "env": {}, "cwd": "", "timeout": 20},
    }}}

    print("=== 2. 真 server 工具发现 ===")
    specs = mcp_client.discover_tools(cfg)
    check("发现 2 个工具", len(specs) == 2, f"got {len(specs)}")
    names = sorted(s["function"]["name"] for s in specs)
    check("工具名带 mcp__ 前缀", "mcp__probe__echo" in names and "mcp__probe__add" in names, str(names))

    print("=== 3. 动态挂载 + 确认闸门判据 ===")
    added = mcp_bridge.enable_mcp(cfg)
    check("挂载 2 个工具", len(added) == 2, str(added))
    check("进入动作白名单", "mcp__probe__add" in capabilities.action_names())
    check("判为高风险（逐项确认）", capabilities.is_high_risk("mcp__probe__add"))
    check("不可撤销（不谎报）", not capabilities.has_undo("mcp__probe__add"))

    print("=== 4. 真调用 ===")
    r = mcp_client.call_tool(cfg, "mcp__probe__add", {"a": 7, "b": 8})
    check("add 调用成功", r.get("ok") and r.get("text") == "15", str(r))
    r = mcp_client.call_tool(cfg, "mcp__probe__echo", {"text": "hi"})
    check("echo 调用成功", r.get("ok") and "hi" in r.get("text", ""), str(r))

    print("=== 5. 降级判据 ===")
    r = mcp_client.call_tool(cfg, "mcp__ghost__x", {})
    check("未配置 server 被拒", not r.get("ok"))
    r = mcp_client.call_tool({"mcp": {"enabled": False}}, "mcp__probe__add", {})
    check("MCP 关闭被拒", not r.get("ok"))

    mcp_bridge.unregister_mcp_tools()
    print(f"\n=== 结果：{passed} PASS / {failed} FAIL ===")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
