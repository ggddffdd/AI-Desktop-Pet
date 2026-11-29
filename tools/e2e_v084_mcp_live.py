"""v0.84.x 真机联调：接真实第三方外部 MCP server（非本仓库自建 probe）。

server = @modelcontextprotocol/server-filesystem（MCP 官方参考实现，经 npx 真启动），
根目录 = D:\\AI-Desktop-Pet\\docs（真实项目目录，只读调用，绝不写文件）。

跑通链路：真 npx 启动 → 真工具发现 → 动态挂载进注册表 → 逐项确认闸门认 →
真调用外部工具 → 真实结果回传 → 与磁盘实际内容核对 → 清理注册。
只调只读工具（list_directory / read_file），不碰写类工具，不破坏项目。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from app import capabilities, mcp_bridge, mcp_client  # noqa: E402
from app.brain import tool_routes  # noqa: E402

TARGET_DIR = os.path.join(ROOT, "docs")
TARGET_FILE = "DESIGN.md"
NPX = "npx"

CFG = {
    "mcp": {
        "enabled": True,
        "servers": {
            "docs": {
                "transport": "stdio",
                "command": NPX,
                "args": ["-y", "@modelcontextprotocol/server-filesystem", TARGET_DIR],
                "env": {},
                "cwd": ROOT,
                "timeout": 120,
            }
        },
    }
}

PASS = 0
FAIL = 0


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {label}" + (f" — {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {label}" + (f" — {detail}" if detail else ""))


def main():
    print("=== v0.84.x 真机联调：真实外部 MCP server ===")
    check("目标目录真实存在", os.path.isdir(TARGET_DIR), TARGET_DIR)
    check("目标文件真实存在", os.path.isfile(os.path.join(TARGET_DIR, TARGET_FILE)))

    print("\n=== 1. 真 npx 启动 + 工具发现（外部 server） ===")
    specs = mcp_client.discover_tools(CFG)
    names = [s["function"]["name"] for s in specs]
    print(f"  发现 {len(names)} 个外部工具：{sorted(names)}")
    check("发现到外部工具", bool(names))
    check("工具名全部带 mcp__ 前缀", all(n.startswith("mcp__") for n in names))
    check("server 名进命名空间（mcp__docs__）", all(n.startswith("mcp__docs__") for n in names))
    check("发现 filesystem 真实工具 list_directory",
          "mcp__docs__list_directory" in names, str(sorted(names))[:160])
    check("inputSchema 已是 OpenAI function 格式",
          all(isinstance(s["function"].get("parameters"), dict) for s in specs))

    print("\n=== 2. 动态挂载进能力注册表 ===")
    added = mcp_bridge.enable_mcp(CFG)
    print(f"  新增注册：{added}")
    check("挂载后进入动作白名单",
          all(n in capabilities.action_names() for n in names), str(len(names)))
    check("全部判为高风险（逐项确认）",
          all(capabilities.is_high_risk(n) for n in names))
    check("不谎报可撤销", all(not capabilities.has_undo(n) for n in names))
    check("确认闸门清单认得外部工具",
          all(n in capabilities.high_risk_names() for n in names))
    check("is_mcp_tool 识别", all(mcp_bridge.is_mcp_tool(n) for n in names))

    print("\n=== 3. 确认闸门文案（validate/revalidate） ===")
    tool_name = "mcp__docs__list_directory"
    label, value = capabilities.validate(tool_name, {"path": "."})
    print(f"  确认文案：{label[:80]}")
    check("确认文案是中文、不含 mcp__ 内部前缀",
          bool(label) and "mcp__" not in label)
    check("确认文案给出可读名 docs.list_directory",
          "docs.list_directory" in label, label[:60])
    check("确认文案带参数预览（用户知道批的是什么）",
          '"path"' in label)
    ok, _msg = capabilities.revalidate(tool_name, value)
    check("revalidate 通过", bool(ok))

    print("\n=== 4. 真调用外部工具 → 真实结果回传 ===")
    result = capabilities.execute(tool_name, value)
    print(f"  ok={result.get('ok') if isinstance(result, dict) else '?'} | "
          f"内容前 120 字：{(result or {}).get('text', '')[:120]}")
    text = ""
    if isinstance(result, dict):
        text = str(result.get("text") or result.get("message") or result.get("result") or "")
    check("外部工具真实执行成功（ok=True）",
          isinstance(result, dict) and bool(result.get("ok")) and bool(text))
    check("回传内容命中真实目录项 DESIGN.md", TARGET_FILE in text, text[:80])
    disk = sorted(os.listdir(TARGET_DIR))
    check("回传内容与磁盘清单一致（真实、非伪造）",
          TARGET_FILE in disk and TARGET_FILE in text)
    verify_ok, verify_msg = capabilities.verify(tool_name, {**value, "result": result})
    check("外部工具如实不谎报本地验证", verify_ok is None and bool(verify_msg), verify_msg)

    print("\n=== 5. read_text_file 真读文件 → 与磁盘逐字比对 ===")
    label2, value2 = capabilities.validate("mcp__docs__read_text_file", {"path": TARGET_FILE})
    result2 = capabilities.execute("mcp__docs__read_text_file", value2)
    payload = str((result2 or {}).get("text") or "")
    with open(os.path.join(TARGET_DIR, TARGET_FILE), encoding="utf-8") as fh:
        head = fh.read(300)
    first_line = head.strip().splitlines()[0][:24]
    check("read_text_file 真读到文件首段（逐字一致）", first_line in payload,
          f"磁盘首行={first_line!r} | 回传前60={payload[:60]!r}")

    print("\n=== 6. 外部工具并进大脑可见工具面 ===")
    from app import ai_client
    base = ai_client.TOOLS
    base_names = {s["function"]["name"] for s in base}
    visible = mcp_bridge.visible_tool_specs(base)
    vnames = {s["function"]["name"] for s in visible}
    check("外部工具出现在可见工具面", tool_name in vnames, f"共 {len(vnames)}")
    check("内置工具一个不少 + 外部工具全加进",
          vnames == base_names | set(names),
          f"内置 {len(base_names)} + 外部 {len(names)} = {len(vnames)}")

    print("\n=== 7. 领域路由不误伤外部工具 ===")
    cfg_rt = {"system": {"enable_tool_routing": True}}
    selected = tool_routes.select_tools(cfg_rt, "读取 docs 里的设计文档")
    sels = {s["function"]["name"] for s in selected}
    check("内置领域裁剪生效（file 域保留）", "create_docx" in sels, f"裁剪后 {len(sels)}")
    merged = mcp_bridge.visible_tool_specs(selected)
    mnames = {s["function"]["name"] for s in merged}
    check("外部工具不参与领域裁剪（裁剪后仍合并可见）",
          tool_name in mnames and len(mnames) == len(sels) + len(names),
          f"{len(sels)} + {len(names)} = {len(mnames)}")

    print("\n=== 8. 清理注册（幂等） ===")
    mcp_bridge.unregister_mcp_tools()
    mcp_bridge.unregister_mcp_tools()
    check("注销后外部工具从白名单消失",
          all(n not in capabilities.action_names() for n in names))
    check("注销后确认闸门清单也不含",
          all(n not in capabilities.high_risk_names() for n in names))
    check("内置工具数未被污染（仍 107）",
          len(ai_client.TOOLS) == 107, str(len(ai_client.TOOLS)))

    print("\n=== 9. 开关关闭时不挂载 ===")
    off = {**CFG, "mcp": {**CFG["mcp"], "enabled": False}}
    check("enabled=false → 不启用", mcp_client.discover_tools(off) == [])

    print(f"\n=== 结果：{PASS} PASS / {FAIL} FAIL ===")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
