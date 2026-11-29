#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HTTP 传输联调用的探针 MCP server（streamable-http / sse 共用）。

为什么需要它：v0.83.0 的 MCP 客户端只联调过 stdio（本地 probe server）。
streamable-http 和 sse 两种传输从未接真外部 server 跑过。这里用**本机** FastMCP
起一个真 HTTP server 进程，工具面与 v0.84.1 联调用的 filesystem server 对齐
（list_directory / read_text_file），根目录锁死在传入的 --root，路径逃逸一律拒绝。

只监听 127.0.0.1，不联网、不需要凭据、不读任何密钥。

用法：
    python _mcp_http_probe_server.py --transport streamable-http --port 8931 --root D:\\AI-Desktop-Pet\\docs
    python _mcp_http_probe_server.py --transport sse --port 8932 --root D:\\AI-Desktop-Pet\\docs

FastMCP 默认路径：streamable-http = /mcp，sse = /sse。
"""
from __future__ import annotations

import argparse
import os
import sys


def _resolve(root: str, path: str) -> str:
    """把相对/绝对 path 钉在 root 内，逃逸返回 None。"""
    candidate = path if os.path.isabs(path) else os.path.join(root, path)
    candidate = os.path.realpath(candidate)
    root_real = os.path.realpath(root)
    if candidate != root_real and not candidate.startswith(root_real + os.sep):
        return None
    return candidate


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", choices=("streamable-http", "sse"), required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--root", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()

    if not os.path.isdir(args.root):
        print(f"[probe-server] 根目录不存在：{args.root}", file=sys.stderr)
        return 2

    from mcp.server.fastmcp import FastMCP

    root = os.path.realpath(args.root)
    mcp = FastMCP("httpdocs")

    @mcp.tool()
    def list_directory(path: str = ".") -> str:
        """列出 root 下的目录内容（文件与子目录名）。"""
        target = _resolve(root, path)
        if target is None:
            return "ERR: 路径越界"
        if not os.path.isdir(target):
            return f"ERR: 不是目录：{path}"
        entries = sorted(os.listdir(target))
        return "\n".join(entries) if entries else "(空目录)"

    @mcp.tool()
    def read_text_file(path: str) -> str:
        """读取 root 下的文本文件，返回前 4000 字符。"""
        target = _resolve(root, path)
        if target is None:
            return "ERR: 路径越界"
        if not os.path.isfile(target):
            return f"ERR: 文件不存在：{path}"
        try:
            with open(target, "r", encoding="utf-8", errors="replace") as handle:
                return handle.read(4000)
        except OSError as exc:
            return f"ERR: {type(exc).__name__}: {exc}"

    # Settings 是 pydantic-settings 模型（所有字段必填），不能重建实例，直接改属性。
    mcp.settings.host = args.host
    mcp.settings.port = args.port
    print(f"[probe-server] transport={args.transport} host={args.host} port={args.port} root={root}",
          flush=True)
    mcp.run(transport=args.transport)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
