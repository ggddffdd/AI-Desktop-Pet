"""v0.97.0 真机验证：MCP 握手卡死时 cancel() 到底有没有真正回收资源。

背景（CHANGELOG v0.92.0 如实记录的挂账）：
- v0.92.0 在两处补了 future.cancel()：
  1) _SessionHolder.close() —— 握手阶段就卡死（server 迟迟不回 initialize），
     优雅关闭超时后补 cancel（mcp_client.py:583）；
  2) _run_in_pool() —— 单次调用超时后补 cancel（mcp_client.py:746）。
- 但 anyio 官方已知 issue agronholm/anyio#1011 承认：BlockingPortal.start_task_soon()
  返回的 Future 调 cancel() 有时不会真正取消底层协程。代码层能做的（调用 cancel）
  已做，"是否 100% 生效"只能在真机上验。

本脚本用真库 + 真子进程 + 真 BlockingPortal（非 mock）验证：
- 场景A：握手卡死。假 server 启动后永不响应 initialize → 验 _SessionHolder.close()
  的 cancel 是否让子进程被回收。
- 场景B：调用卡死。假 server 正常完成握手、但 call 时永久挂起 → 验 _run_in_pool()
  的 cancel 是否让子进程被回收。

两个场景各跑在独立子进程中（_POOL 是模块单例，同进程连跑会互相污染）。

判据：
- 功能层（必过）：卡死时调用方在 timeout 后返回错误，不挂死主线程。
- 资源层（观察）：cancel 后 server 子进程是否消失 + 是否出现 anyio#1011 的
  "Attempted to exit cancel scope in a different task" 异常。
  子进程消失  → cancel 让资源得到回收（即便清理过程抛了 anyio 异常）。
  子进程残留  → anyio#1011 命中：cancel 调用了但底层协程/子进程没被真取消。
  无论哪种都如实报告，结尾强制清理残留子进程，不留孤儿。

依赖：mcp 1.26.0 / anyio / psutil（系统 Python312 已具备）。不参与打包。
用法：python tools/e2e_v097_mcp_cancel_live.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

TIMEOUT = 3          # server 握手/调用超时（秒）
GRACE = 2            # holder.close 优雅等待（秒）

# 内嵌假 server：用唯一 marker 让父进程能精确追踪它们的 PID
HANG_INIT = '''\
import sys, time, os
open(sys.argv[1], "w").write(str(os.getpid()))
time.sleep(3600)   # 启动后永不读 stdin、永不输出 → initialize 请求石沉大海
'''

HANG_CALL = '''\
import sys, os, anyio
open(sys.argv[1], "w").write(str(os.getpid()))
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool, TextContent
srv = Server("hang-call")
@srv.list_tools()
async def _l():
    return [Tool(name="slow", description="hang", inputSchema={"type": "object", "properties": {}})]
@srv.call_tool()
async def _c(name, arguments):
    await anyio.sleep(3600)   # 握手正常，调用阶段卡死
    return [TextContent(type="text", text="never")]
async def _m():
    async with stdio_server() as (r, w):
        await srv.run(r, w, srv.create_initialization_options())
anyio.run(_m)
'''

# 单个场景的子进程执行体：跑真 mcp_client，把可观测事实以 JSON 打到最后一行
CHILD = '''\
import json, os, sys, time
sys.path.insert(0, {root!r})
from app import mcp_client
import psutil
scenario = sys.argv[1]
init_script, call_script, m1, m2 = sys.argv[2:6]
TIMEOUT, GRACE = {timeout!r}, {grace!r}

def find_pid(marker):
    hits = []
    for p in psutil.process_iter(["cmdline"]):
        try:
            if any(marker in a for a in (p.info.get("cmdline") or [])):
                hits.append(p.pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return hits

def alive(pid):
    try:
        p = psutil.Process(pid)
        return p.is_running() and p.status() != psutil.STATUS_ZOMBIE
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False

def wait_gone(pids, secs):
    end = time.time() + secs
    while time.time() < end:
        if not any(alive(p) for p in pids):
            return True
        time.sleep(0.2)
    return not any(alive(p) for p in pids)

out = {{"scenario": scenario}}
try:
    if scenario == "A":
        marker, script = m1, init_script
        spec = {{"transport": "stdio", "command": sys.executable, "args": [script, marker],
                 "env": {{}}, "cwd": "", "timeout": TIMEOUT}}
        cfg = {{"mcp": {{"enabled": True, "servers": {{"hanginit": spec}}, "reuse_sessions": True}}}}
        t0 = time.time()
        tools = mcp_client.discover_tools(cfg)
        out["elapsed"] = round(time.time() - t0, 1)
        out["returned_count"] = len(tools) if isinstance(tools, list) else -1
        out["returned_ok"] = isinstance(tools, list) and len(tools) == 0
    else:
        marker, script = m2, call_script
        spec = {{"transport": "stdio", "command": sys.executable, "args": [script, marker],
                 "env": {{}}, "cwd": "", "timeout": TIMEOUT}}
        cfg = {{"mcp": {{"enabled": True, "servers": {{"hangcall": spec}}, "reuse_sessions": True}}}}
        t0 = time.time()
        tools = mcp_client.discover_tools(cfg)
        out["discover_count"] = len(tools) if isinstance(tools, list) else -1
        out["discover_elapsed"] = round(time.time() - t0, 1)
        r = mcp_client.call_tool(cfg, "mcp__hangcall__slow", {{}})
        out["elapsed"] = round(time.time() - t0, 1)
        out["returned_ok"] = isinstance(r, dict) and bool(r.get("timeout"))
        out["returned_count"] = 1

    # 用 server 自报的 PID（marker 文件内容），不用命令行匹配 ——
    # 命令行匹配会把本子进程自己也算进去（我们的参数里含 marker 路径），
    # 导致 wait_gone 永远 False、误报"残留"。
    pids = []
    for _ in range(60):
        try:
            with open(marker) as fh:
                sp = fh.read().strip()
            if sp.isdigit() and alive(int(sp)):
                pids = [int(sp)]
                break
        except (OSError, ValueError):
            pass
        time.sleep(0.1)
    out["pids"] = pids
    # cancel 已经发生过（超时返回后），此时观察子进程是否被回收
    out["gone_after_cancel"] = wait_gone(pids, 2.0) if pids else None
    try:
        mcp_client._POOL.close_all(timeout=GRACE)
    except Exception:
        pass
    out["gone_after_closeall"] = wait_gone(pids, 2.0) if pids else None
except Exception as exc:
    out["error"] = repr(exc)
print("RESULT_JSON=" + json.dumps(out))
'''


def run_scenario(scenario, init_script, call_script, m1, m2):
    """在独立子进程跑一个场景，返回 (结果dict, stderr文本)。"""
    code = CHILD.format(root=ROOT, timeout=TIMEOUT, grace=GRACE)
    proc = subprocess.run(
        [PY, "-c", code, scenario, init_script, call_script, m1, m2],
        cwd=ROOT, capture_output=True, text=True, timeout=120,
    )
    result = None
    for line in proc.stdout.splitlines():
        if line.startswith("RESULT_JSON="):
            result = json.loads(line[len("RESULT_JSON="):])
    stderr = proc.stdout + proc.stderr  # anyio 异常打到 stderr
    return result or {"error": "子进程无 RESULT_JSON", "scenario": scenario}, stderr


def cleanup(markers):
    import psutil
    for marker in markers:
        for p in psutil.process_iter(["cmdline"]):
            try:
                if any(marker in a for a in (p.info.get("cmdline") or [])):
                    psutil.Process(p.pid).kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass


def main() -> int:
    print("=" * 66)
    print("MCP cancel 真机验证（真库 + 真子进程 + 真 BlockingPortal）")
    print("=" * 66)
    print(f"超时={TIMEOUT}s 优雅等待={GRACE}s | "
          f"mcp={__import__('importlib.metadata', fromlist=['v']).version('mcp')}")
    import psutil
    print(f"psutil={psutil.__version__}")

    tmp = tempfile.mkdtemp(prefix="mcp_cancel_probe_")
    init_script = os.path.join(tmp, "hang_init_server.py")
    call_script = os.path.join(tmp, "hang_call_server.py")
    with open(init_script, "w", encoding="utf-8") as f:
        f.write(HANG_INIT)
    with open(call_script, "w", encoding="utf-8") as f:
        f.write(HANG_CALL)
    m1 = os.path.join(tmp, "m1.pid")
    m2 = os.path.join(tmp, "m2.pid")
    markers = [m1, m2]

    try:
        results = {}
        stderrs = {}
        for scenario in ("A", "B"):
            print(f"\n【场景{'A：握手卡死' if scenario == 'A' else 'B：调用卡死'}】")
            result, stderr = run_scenario(scenario, init_script, call_script, m1, m2)
            results[scenario] = result
            stderrs[scenario] = stderr
            if "error" in result:
                print(f"  [FAIL] 子进程异常: {result['error']}")
                continue
            print(f"  功能层：返回={result.get('returned_ok')} "
                  f"耗时={result.get('elapsed')}s "
                  f"捕获PID={result.get('pids')}")
            if scenario == "B":
                print(f"          discover 工具={result.get('discover_count')} "
                      f"({result.get('discover_elapsed')}s)")

        print("\n" + "=" * 66)
        print("判据汇总")
        print("=" * 66)
        all_func_ok = True
        observations = []
        for scenario in ("A", "B"):
            r = results[scenario]
            name = "A 握手卡死" if scenario == "A" else "B 调用卡死"
            if "error" in r:
                print(f"[{name}] 功能层 FAIL（子进程异常）")
                all_func_ok = False
                continue
            func_ok = bool(r.get("returned_ok"))
            bounded = (r.get("elapsed") or 999) < TIMEOUT + GRACE + 10
            print(f"[{name}] 功能层 {'PASS' if func_ok and bounded else 'FAIL'}"
                  f"（不挂死={func_ok}，耗时受控={bounded}）")
            all_func_ok &= func_ok and bounded

            pids = r.get("pids") or []
            if not pids:
                observations.append(f"{name}: 未捕获子进程 PID，资源层无法判定")
            elif r.get("gone_after_cancel"):
                observations.append(f"{name}: cancel 后子进程被回收 ✅")
            elif r.get("gone_after_closeall"):
                observations.append(f"{name}: cancel 未回收，close_all 后回收（部分生效）")
            else:
                observations.append(f"{name}: 子进程仍残留 ⚠️（anyio#1011 命中）")

            # anyio#1011 的直接证据：跨 task 退出 cancel scope
            if "Attempted to exit cancel scope in a different task" in stderrs[scenario]:
                observations.append(f"{name}: 捕获 anyio#1011 特征异常 "
                                    f"'Attempted to exit cancel scope in a different task'")

        print("\n功能层总体：" + ("全部 PASS（卡死时超时返回、不挂死主线程）" if all_func_ok else "有 FAIL"))
        print("资源层观察（anyio#1011 相关）：")
        for obs in observations:
            print("  - " + obs)
        print("\n说明：资源层为如实观察项，非强 PASS/FAIL —— anyio#1011 是上游已知局限，")
        print("应用层已调用 cancel，是否真取消底层协程由 anyio 决定。残留子进程已强制清理。")
        print("=" * 66)
        return 0 if all_func_ok else 1
    finally:
        cleanup(markers)


if __name__ == "__main__":
    raise SystemExit(main())
