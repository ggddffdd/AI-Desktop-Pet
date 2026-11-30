# -*- coding: utf-8 -*-
"""v0.86.0 MCP 会话复用端到端验证（真 server，非 mock）。

判据（任一条不满足即 FAIL）：
  1. reuse_sessions=true 时，discover + 连续 N 次调用全部成功
  2. 全程只启动 1 个 server 进程（会话复用生效，不是每次新建）
  3. 复用模式下第 2 次起的调用耗时 ≤ 首次的 50%（没有重复握手）
  4. reuse_sessions=false 时的调用次数 == 进程启动次数（回退路径语义正确）
  5. shutdown_sessions() 后子进程全部退出、且池可再次使用（不永久失效）

用法：
    python tools/e2e_v086_session_reuse.py
    python tools/e2e_v086_session_reuse.py --config path/to/config.json
未指定 --config 时默认读 dist/AI-Desktop-Pet/config.json。
"""
import argparse
import copy
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import mcp_client  # noqa: E402

DEFAULT_CONFIG = os.path.join(ROOT, "dist", "AI-Desktop-Pet", "config.json")
CALLS = 4

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (("  | " + detail) if detail else ""))


def errlog_path():
    return os.path.join(mcp_client._base_dir(), mcp_client._ERRLOG_NAME)


def launches():
    path = errlog_path()
    if not os.path.exists(path):
        return 0
    with open(path, encoding="utf-8", errors="replace") as handle:
        return handle.read().count("launch server=")


def node_procs():
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-CimInstance Win32_Process -Filter \"Name='node.exe'\" | "
             "Where-Object {$_.CommandLine -like '*server-filesystem*'}).Count"],
            capture_output=True, text=True, timeout=30)
        return int((proc.stdout or "0").strip() or 0)
    except Exception:
        return -1


def pick_server(cfg):
    servers = mcp_client.parse_servers(cfg)
    for name, spec in servers.items():
        if spec["transport"] == "stdio":
            return name, spec
    return (next(iter(servers.items())) if servers else (None, None))


def pick_tool(tools):
    """挑一个能安全反复调用的只读工具。

    优先 list_* / search_*（只读、可重复），并保证所有 required 参数都有可填值；
    read_file 这类需要真实文件内容的工具只在没有更好选择时才用。
    """
    def required_fillable(schema):
        required = schema.get("required") or []
        properties = schema.get("properties") or {}
        values = {}
        for key in required:
            prop = properties.get(key) or {}
            if prop.get("enum"):
                values[key] = prop["enum"][0]
                continue
            kind = str(prop.get("type") or "string")
            if kind == "string" and ("dir" in key.lower() or "path" in key.lower()
                                     or "root" in key.lower()):
                values[key] = os.path.join(ROOT, "docs")
            elif kind == "string":
                values[key] = ""
            elif kind == "integer" or kind == "number":
                values[key] = 1
            elif kind == "boolean":
                values[key] = False
            else:
                return None
        return values

    candidates = []
    for spec in tools:
        fn = spec.get("function") or {}
        name = str(fn.get("name") or "")
        short = name.rsplit("__", 1)[-1]
        slot = required_fillable(fn.get("parameters") or {})
        if slot is None:
            continue
        score = 0
        if short.startswith(("list_", "search_")):
            score += 2
        if short in ("read_file", "read_text_file"):
            score -= 1
        candidates.append((score, name, slot))
    if not candidates:
        return None, None
    candidates.sort(key=lambda item: -item[0])
    _score, name, slot = candidates[0]
    return name, slot


def run_batch(cfg, server, reuse, tool_name, arguments):
    """跑一批调用，返回 (all_ok, first_secs, other_secs, launches_delta)。"""
    cfg = copy.deepcopy(cfg)
    cfg["mcp"]["reuse_sessions"] = reuse
    mcp_client.shutdown_sessions()
    time.sleep(0.5)
    base = launches()

    t0 = time.time()
    first = mcp_client.call_tool(cfg, tool_name, dict(arguments))
    first_secs = time.time() - t0
    all_ok = bool(first.get("ok"))
    others = []
    for _ in range(CALLS - 1):
        t = time.time()
        r = mcp_client.call_tool(cfg, tool_name, dict(arguments))
        others.append(time.time() - t)
        all_ok = all_ok and bool(r.get("ok"))
    delta = launches() - base
    mcp_client.shutdown_sessions()
    time.sleep(0.5)
    return all_ok, first_secs, others, delta


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    args = parser.parse_args()

    if not os.path.exists(args.config):
        print("FAIL 配置文件不存在：" + args.config)
        return 1
    cfg = json.load(open(args.config, encoding="utf-8"))
    if not mcp_client.mcp_enabled(cfg):
        print("SKIP 配置文件里 mcp.enabled 不是 true，无 server 可测")
        return 0
    if not mcp_client.sdk_available():
        print("FAIL MCP SDK 不可用：" + mcp_client.sdk_status())
        return 1

    server, spec = pick_server(cfg)
    if server is None:
        print("SKIP 没有可用的 server")
        return 0

    tools = mcp_client.discover_tools(cfg)
    check("discover 至少发现 1 个工具", len(tools) >= 1, "tools=%d server=%s" % (len(tools), server))
    if not tools:
        return report()

    tool_name, arguments = pick_tool(tools)
    if tool_name is None:
        print("SKIP 没有找到可安全重复调用的只读工具")
        return report()
    check("选中可重复调用的只读工具", True, "tool=" + tool_name)

    print("--- reuse=true ---")
    ok, first, others, delta = run_batch(cfg, server, True, tool_name, arguments)
    check("复用模式：全部调用成功", ok, "tool=" + tool_name)
    check("复用模式：只启动 1 个 server 进程", delta == 1, "launches=%d" % delta)
    if others:
        avg = sum(others) / len(others)
        check("复用模式：后续调用无重复握手（均值 ≤ 首次 50%）",
              avg <= max(0.05, first * 0.5), "first=%.3fs avg_rest=%.3fs" % (first, avg))
        check("复用模式：后续调用均为秒内完成", max(others) < 1.0,
              "max=%.3fs" % max(others))

    print("--- reuse=false（回退路径）---")
    ok2, _f2, _o2, delta2 = run_batch(cfg, server, False, tool_name, arguments)
    check("回退路径：全部调用成功", ok2, "tool=" + tool_name)
    check("回退路径：每次调用各起一个进程（语义正确）", delta2 == CALLS,
          "launches=%d 期望=%d" % (delta2, CALLS))

    print("--- 关闭与复活 ---")
    mcp_client.shutdown_sessions()
    time.sleep(1.5)
    remain = node_procs()
    check("关闭后无残留 server 子进程", remain == 0, "node=%d" % remain)
    portal = mcp_client._POOL._ensure_portal()
    check("关闭后池可重建（不永久失效）", portal is not None)
    mcp_client.shutdown_sessions()

    return report()


def report():
    total = len(results)
    passed = sum(1 for _n, ok, _d in results if ok)
    print("\n%d/%d PASS" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
