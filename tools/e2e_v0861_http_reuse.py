# -*- coding: utf-8 -*-
"""v0.86.1 MCP 会话复用 · HTTP 传输端到端验证（真 server，非 mock）。

为什么单独一个脚本：`e2e_v086_session_reuse.py` 的 `pick_server()` 只挑 stdio，
于是 v0.86.0 声称的第二个收益——「HTTP 传输不再因每次新建会话而堆积」——**从未被验证**。
v0.85.0 实测过 HTTP 约 2 次真调用后全部超时；复用是否真的根治，只能拿真 HTTP server 说话。

做法：本机起 `tools/_mcp_http_probe_server.py`（127.0.0.1 随机端口，零公网、零凭据），
对 streamable-http 跑完整链路。两条独立判据组：

  A. reuse=true  ：discover 出工具 → 连续 N 次调用全成功 → 后续调用远快于首次
                   → shutdown_sessions() 干净退出（无异常、无残留）
  B. reuse=false ：**另起一个全新 server 进程**再测（同一 server 被断过会话后单 worker 会卡，
                   那是探针的问题不是客户端的；换新进程才能干净对照回退路径）

用法：
    py tools/e2e_v0861_http_reuse.py
    py tools/e2e_v0861_http_reuse.py --calls 8
注意：需要装 mcp 的解释器（本机是系统 Python 3.12，命令 `py`）。
"""
import argparse
import os
import socket
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import mcp_client  # noqa: E402

DOCS = os.path.join(ROOT, "docs")
PROBE = os.path.join(ROOT, "tools", "_mcp_http_probe_server.py")
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (("  | " + detail) if detail else ""))


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_port(port, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.2)
    return False


def spawn(port):
    proc = subprocess.Popen(
        [sys.executable, PROBE, "--transport", "streamable-http",
         "--port", str(port), "--root", DOCS],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    if not wait_port(port):
        proc.kill()
        return None
    return proc


def kill(proc):
    if proc is None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except Exception:
        proc.kill()
    time.sleep(0.8)


def cfg_for(port, reuse):
    return {
        "mcp": {
            "enabled": True,
            "reuse_sessions": reuse,
            "servers": {
                "httpdocs": {
                    "transport": "streamable-http",
                    "url": "http://127.0.0.1:%d/mcp" % port,
                    "timeout": 15,
                }
            },
        }
    }


def first_tool_argument(tools):
    """挑第一个工具，并把 required 里形似路径的参数填成 docs 目录。"""
    for spec in tools:
        fn = spec.get("function") or {}
        params = fn.get("parameters") or {}
        required = params.get("required") or []
        properties = params.get("properties") or {}
        values = {}
        usable = True
        for key in required:
            prop = properties.get(key) or {}
            if prop.get("enum"):
                values[key] = prop["enum"][0]
                continue
            if str(prop.get("type") or "string") != "string":
                usable = False
                break
            values[key] = "." if ("path" in key.lower() or "dir" in key.lower()) else ""
        if usable:
            return str(fn.get("name") or ""), values
    return None, None


def group_reuse(calls):
    """A 组：reuse=true，真 HTTP server 上连续调用。"""
    port = free_port()
    proc = spawn(port)
    check("A 探针 HTTP server 已启动", proc is not None, "port=%d" % port)
    if proc is None:
        return
    try:
        cfg = cfg_for(port, True)
        t0 = time.time()
        tools = mcp_client.discover_tools(cfg)
        discover_secs = time.time() - t0
        check("A HTTP discover 发现工具", len(tools) >= 1,
              "%d tools, %.2fs" % (len(tools), discover_secs))
        if not tools:
            return
        tool_name, arguments = first_tool_argument(tools)
        check("A 选中可调用工具", tool_name is not None, str(tool_name))
        if tool_name is None:
            return

        times = []
        ok_count = 0
        for _ in range(calls):
            t = time.time()
            value = mcp_client.call_tool(cfg, tool_name, dict(arguments))
            times.append(time.time() - t)
            ok_count += 1 if value.get("ok") else 0
        check("A 复用模式：%d 次调用全部成功" % calls, ok_count == calls,
              "%d/%d 成功，耗时 %s" % (ok_count, calls,
                                       ", ".join("%.0fms" % (x * 1000) for x in times)))
        # v0.85.0 的病征是「第 3/6 次起必然超时」；这里专门看后半段
        if calls >= 4:
            tail = times[len(times) // 2:]
            check("A 调用后半段无超时（v0.85.0 的病征已消失）",
                  all(x < 3.0 for x in tail),
                  "后半段 max=%.2fs" % max(tail))
        if len(times) > 1:
            avg_rest = sum(times[1:]) / (len(times) - 1)
            check("A 后续调用无需重复握手（均值 ≤ 首次 50%）",
                  avg_rest <= max(0.05, times[0] * 0.5),
                  "first=%.3fs avg_rest=%.3fs" % (times[0], avg_rest))

        print("A shutdown_sessions() ...")
        mcp_client.shutdown_sessions()
        check("A 关闭后无异常（复用会话能干净退出）", True, "未抛异常")
    finally:
        kill(proc)


def group_fallback(calls):
    """B 组：reuse=false，**全新** server 进程上测回退路径。"""
    port = free_port()
    proc = spawn(port)
    check("B 探针 HTTP server 已启动（全新进程）", proc is not None, "port=%d" % port)
    if proc is None:
        return
    try:
        cfg = cfg_for(port, False)
        tools = mcp_client.discover_tools(cfg)
        check("B 回退路径 discover 发现工具", len(tools) >= 1, "%d tools" % len(tools))
        if not tools:
            return
        tool_name, arguments = first_tool_argument(tools)
        if tool_name is None:
            check("B 选中可调用工具", False, "无可用工具")
            return
        ok_count = 0
        for _ in range(min(calls, 3)):
            value = mcp_client.call_tool(cfg, tool_name, dict(arguments))
            ok_count += 1 if value.get("ok") else 0
        check("B 回退路径：调用全部成功", ok_count == min(calls, 3),
              "%d/%d" % (ok_count, min(calls, 3)))
    finally:
        kill(proc)


def report():
    total = len(results)
    passed = sum(1 for _n, ok, _d in results if ok)
    print("\n%d/%d PASS" % (passed, total))
    return 0 if passed == total else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--calls", type=int, default=6)
    args = parser.parse_args()

    if not mcp_client.sdk_available():
        print("FAIL MCP SDK 不可用：" + mcp_client.sdk_status())
        return 1
    if not os.path.exists(PROBE):
        print("FAIL 探针 server 缺失：" + PROBE)
        return 1

    print("--- A：reuse=true on streamable-http ---")
    group_reuse(args.calls)
    print("--- B：reuse=false（回退路径，全新 server）---")
    group_fallback(args.calls)
    return report()


if __name__ == "__main__":
    sys.exit(main())
