"""临时探针：真实 MCP stdio server，用于验证 SDK 的 tools/list 与 tools/call 结构。

仅开发期真库验证用，不参与打包、不入库（验证完删除）。
"""
import anyio
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool, TextContent

server = Server("probe-server")


@server.list_tools()
async def _list_tools():
    return [
        Tool(
            name="echo",
            description="Echo back the given text",
            inputSchema={
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
        ),
        Tool(
            name="add",
            description="Add two numbers",
            inputSchema={
                "type": "object",
                "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
                "required": ["a", "b"],
            },
        ),
    ]


@server.call_tool()
async def _call_tool(name, arguments):
    if name == "echo":
        return [TextContent(type="text", text="ECHO:" + str(arguments.get("text", "")))]
    if name == "add":
        return [TextContent(type="text", text=str(int(arguments["a"]) + int(arguments["b"])))]
    return [TextContent(type="text", text="UNKNOWN:" + name)]


async def _main():
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    anyio.run(_main)
