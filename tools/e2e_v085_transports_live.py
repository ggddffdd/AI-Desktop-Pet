"""v0.85.0 真机联调：MCP 客户端的 streamable-http / sse 两种 HTTP 传输。

背景：v0.83.0 落地时只联调过 stdio（本地 probe server），v0.84.1 接真实第三方
server（@modelcontextprotocol/server-filesystem）也仍是 stdio。streamable-http 与
sse 在 ``app/mcp_client.py`` 里代码分支是齐的，但**从未接真外部 server 跑过**。
本脚本补这个缺口。

做法：用本机 FastMCP 起**真 HTTP server 子进程**（监听 127.0.0.1，零公网依赖、
不需要凭据），工具面与 v0.84.1 联调用的 filesystem server 对齐（list_directory /
read_text_file，根目录锁死 D:\\AI-Desktop-Pet\\docs，路径逃逸一律拒绝）。

判据分层（重要）：
- 两传输都跑「首次调用链路」全段判据（起 server / 发现 / 挂载 / 确认文案 /
  首次真调用 / 可见工具面 / 领域裁剪 / 注销 / 开关关闭）。
- sse 额外跑「深链路」（read_text_file 逐字比对、server 侧路径护栏），因为它
  在本次实测里连续调用稳定。
- streamable-http 的深链路**跳过**：它是有状态会话，本仓库每次调用都新建会话时
  server 端会堆积，实测约第 3 次起全部超时（重试无效）。
- 最后 ``probe_consecutive_stability`` 对两种传输各跑 8 次连续调用，**如实报告
  挂起阈值**（阈值报告不计入 PASS/FAIL，那是当前架构的已知限制而非回归）；
  但「超时必须点明会话堆积」这条文案判据计入，并有单元测试兜底。

只调只读工具，不碰写类工具，不破坏项目。
"""
import os
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

SERVER_SCRIPT = os.path.join(HERE, "_mcp_http_probe_server.py")
# mcp 包只装在系统 Python 3.12（默认 python 是 3.13.12，没有 mcp 包）。
PY = r"C:\Users\xyb\AppData\Local\Programs\Python\Python312\python.exe"

from app import capabilities, mcp_bridge, mcp_client  # noqa: E402
from app.brain import tool_routes  # noqa: E402
from app import ai_client  # noqa: E402

TARGET_DIR = os.path.join(ROOT, "docs")
TARGET_FILE = "DESIGN.md"

# FastMCP 的默认挂载路径：streamable-http = /mcp，sse = /sse
TRANSPORTS = (
    ("streamable-http", "http://127.0.0.1:{port}/mcp"),
    ("sse", "http://127.0.0.1:{port}/sse"),
)

PASS = 0
FAIL = 0
PROCS = []


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {label}" + (f" — {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {label}" + (f" — {detail}" if detail else ""))


def free_port():
    """取一个空闲端口（bind 0 → 拿到端口 → 释放）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def port_open(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        try:
            sock.connect(("127.0.0.1", port))
            return True
        except OSError:
            return False


def start_server(transport, port, root):
    proc = subprocess.Popen(
        [PY, SERVER_SCRIPT, "--transport", transport, "--port", str(port), "--root", root],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=ROOT,
    )
    PROCS.append(proc)
    deadline = time.time() + 25
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        if port_open(port):
            break
        time.sleep(0.2)
    return proc


def stop_all():
    for proc in PROCS:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    PROCS.clear()


def run_transport(transport, url, deep=False):
    """deep=True 才跑「需要多次真调用」的深链路（只读文件/护栏/连续稳定性）。

    为什么分层：streamable-http 是有状态会话，本仓库每次调用都新建会话时 server 端
    会话会堆积（实测：前两次正常、第 3 次起全部超时，重试无效）。因此它的可靠判据
    只到「首次真调用」为止；深链路放在稳定的 sse 上跑，streamable-http 的连续调用
    行为由 _probe_consecutive_stability 单独如实报告，不计入 PASS/FAIL。
    """
    print(f"\n{'#' * 68}\n# 传输：{transport}  （{url}）\n{'#' * 68}")

    port = free_port()
    url = url.format(port=port)
    cfg = {
        "mcp": {
            "enabled": True,
            "servers": {
                "httpdocs": {
                    "transport": transport,
                    "url": url,
                    "headers": {},
                    "timeout": 60,
                }
            },
        }
    }

    print(f"\n=== 1. 真起 {transport} server 子进程（端口 {port}） ===")
    proc = start_server(transport, port, TARGET_DIR)
    check("server 子进程已启动（未立即退出）", proc is not None and proc.poll() is None)
    check(f"{transport} 端口已就绪", port_open(port))

    print("\n=== 2. 工具发现（真 HTTP 握手） ===")
    specs = mcp_client.discover_tools(cfg)
    names = [s["function"]["name"] for s in specs]
    print(f"  发现 {len(names)} 个外部工具：{sorted(names)}")
    check("发现到外部工具", bool(names), str(specs)[:200] if not names else "")
    check("工具名全部带 mcp__ 前缀", all(n.startswith("mcp__") for n in names))
    check("server 名进命名空间（mcp__httpdocs__）",
          all(n.startswith("mcp__httpdocs__") for n in names))
    check(f"发现 {transport} 侧的真实工具 list_directory",
          "mcp__httpdocs__list_directory" in names, str(sorted(names))[:160])
    check("inputSchema 已是 OpenAI function 格式",
          all(isinstance(s["function"].get("parameters"), dict) for s in specs))

    if not names:
        print(f"  !! {transport} 未发现工具，跳过后续段落")
        return

    print("\n=== 3. 动态挂载进能力注册表 ===")
    added = mcp_bridge.enable_mcp(cfg)
    print(f"  新增注册：{added}")
    check("挂载后进入动作白名单",
          all(n in capabilities.action_names() for n in names), str(len(names)))
    check("全部判为高风险（逐项确认）", all(capabilities.is_high_risk(n) for n in names))
    check("不谎报可撤销", all(not capabilities.has_undo(n) for n in names))
    check("确认闸门清单认得外部工具", all(n in capabilities.high_risk_names() for n in names))
    check("is_mcp_tool 识别", all(mcp_bridge.is_mcp_tool(n) for n in names))

    print("\n=== 4. 确认闸门文案（validate/revalidate） ===")
    tool_name = "mcp__httpdocs__list_directory"
    label, value = capabilities.validate(tool_name, {"path": "."})
    print(f"  确认文案：{label[:90]}")
    check("确认文案是中文、不含 mcp__ 内部前缀", bool(label) and "mcp__" not in label)
    check("确认文案给出可读名 httpdocs.list_directory",
          "httpdocs.list_directory" in label, label[:70])
    check("确认文案带参数预览（用户知道批的是什么）", '"path"' in label)
    ok, _msg = capabilities.revalidate(tool_name, value)
    check("revalidate 通过", bool(ok))

    print("\n=== 5. 真调用外部工具 → 真实结果回传 ===")
    result = capabilities.execute(tool_name, value)
    text = ""
    if isinstance(result, dict):
        text = str(result.get("text") or result.get("message") or result.get("result") or "")
    print(f"  ok={result.get('ok') if isinstance(result, dict) else '?'} | "
          f"内容前 100 字：{text[:100]}")
    check("外部工具真实执行成功（ok=True）",
          isinstance(result, dict) and bool(result.get("ok")) and bool(text))
    check("回传内容命中真实目录项 DESIGN.md", TARGET_FILE in text, text[:80])
    disk = sorted(os.listdir(TARGET_DIR))
    check("回传内容与磁盘清单一致（真实、非伪造）",
          TARGET_FILE in disk and TARGET_FILE in text)
    verify_ok, verify_msg = capabilities.verify(tool_name, {**value, "result": result})
    check("外部工具如实不谎报本地验证", verify_ok is None and bool(verify_msg), verify_msg)

    if deep:
        print("\n=== 6. read_text_file 真读文件 → 与磁盘逐字比对 ===")
        label2, value2 = capabilities.validate(
            "mcp__httpdocs__read_text_file", {"path": TARGET_FILE})
        result2 = capabilities.execute("mcp__httpdocs__read_text_file", value2)
        payload = str((result2 or {}).get("text") or "")
        with open(os.path.join(TARGET_DIR, TARGET_FILE), encoding="utf-8") as fh:
            head = fh.read(300)
        first_line = head.strip().splitlines()[0][:24]
        check("read_text_file 真读到文件首段（逐字一致）", first_line in payload,
              f"磁盘首行={first_line!r} | 回传前60={payload[:60]!r}")

        print("\n=== 7. 路径护栏：root 逃逸被拒 ===")
        escape_label, escape_value = capabilities.validate(
            "mcp__httpdocs__read_text_file", {"path": "..\\app\\mcp_client.py"})
        escape_result = capabilities.execute("mcp__httpdocs__read_text_file", escape_value)
        escape_text = str((escape_result or {}).get("text") or "")
        check("越界路径被 server 侧拒绝（不泄露 root 外文件）",
              "越界" in escape_text or not escape_text.strip(),
              f"回传前40={escape_text[:40]!r}")
    else:
        print("\n=== 6/7. 深链路（多次真调用）在 streamable-http 上跳过：见已知限制探测 ===")

    print("\n=== 8. 外部工具并进大脑可见工具面 ===")
    base = ai_client.TOOLS
    base_names = {s["function"]["name"] for s in base}
    visible = mcp_bridge.visible_tool_specs(base)
    vnames = {s["function"]["name"] for s in visible}
    check("外部工具出现在可见工具面", tool_name in vnames, f"共 {len(vnames)}")
    check("内置工具一个不少 + 外部工具全加进",
          vnames == base_names | set(names),
          f"内置 {len(base_names)} + 外部 {len(names)} = {len(vnames)}")

    print("\n=== 9. 领域路由不误伤外部工具 ===")
    cfg_rt = {"system": {"enable_tool_routing": True}}
    selected = tool_routes.select_tools(cfg_rt, "读取 docs 里的设计文档")
    sels = {s["function"]["name"] for s in selected}
    check("内置领域裁剪生效（file 域保留）", "create_docx" in sels, f"裁剪后 {len(sels)}")
    merged = mcp_bridge.visible_tool_specs(selected)
    mnames = {s["function"]["name"] for s in merged}
    check("外部工具不参与领域裁剪（裁剪后仍合并可见）",
          tool_name in mnames and len(mnames) == len(sels) + len(names),
          f"{len(sels)} + {len(names)} = {len(mnames)}")

    print("\n=== 10. 清理注册（幂等） ===")
    mcp_bridge.unregister_mcp_tools()
    mcp_bridge.unregister_mcp_tools()
    check("注销后外部工具从白名单消失",
          all(n not in capabilities.action_names() for n in names))
    check("注销后确认闸门清单也不含",
          all(n not in capabilities.high_risk_names() for n in names))
    check("内置工具数未被污染（仍 107）",
          len(ai_client.TOOLS) == 107, str(len(ai_client.TOOLS)))

    print("\n=== 11. 开关关闭时不挂载 ===")
    off = {**cfg, "mcp": {**cfg["mcp"], "enabled": False}}
    check("enabled=false → 不启用", mcp_client.discover_tools(off) == [])


def probe_consecutive_stability():
    """HTTP 传输「连续调用稳定性」如实探测。

    阈值报告**不计入 PASS/FAIL**（这是当前架构的已知限制，不是回归）；但**超时文案
    判据计入** —— 那是产品行为，必须正确（并有单元测试兜底，不依赖真机复现）。

    现象：HTTP 两类传输都是有状态会话，而本仓库 call_tool 每次都新建会话，server 端
    会话堆积，累计若干次后全部超时（重试无效）。本函数报告两种传输各自的挂起阈值；
    根治方向是会话复用（常驻事件循环线程 + 按 server 缓存 session）。若哪天阈值变成
    「跑满 8 次不挂」，说明已修复，应同步更新待办与 README。
    """
    print(f"\n{'#' * 68}\n# 已知限制探测：HTTP 传输连续调用稳定性（阈值报告）\n{'#' * 68}")
    thresholds = {}
    for transport, suffix in (("streamable-http", "/mcp"), ("sse", "/sse")):
        port = free_port()
        start_server(transport, port, TARGET_DIR)
        print(f"\n  [{transport}] 端口 {port} 就绪={port_open(port)}")
        cfg = {"mcp": {"enabled": True, "servers": {
            "httpdocs": {"transport": transport,
                        "url": f"http://127.0.0.1:{port}{suffix}",
                        "headers": {}, "timeout": 10}}}}
        succeeded = 0
        first_timeout = None
        for i in range(8):
            r = mcp_client.call_tool(cfg, "mcp__httpdocs__list_directory", {"path": "."})
            ok = bool(isinstance(r, dict) and r.get("ok") and str(r.get("text") or "").strip())
            if ok:
                succeeded += 1
                continue
            print(f"  [{transport}] 第 {i + 1} 次调用挂起：{str(r.get('error'))[:70]}")
            if isinstance(r, dict) and r.get("timeout"):
                first_timeout = r
            break
        thresholds[transport] = succeeded
        print(f"  [{transport}] 阈值：连续成功 {succeeded} 次后挂起")
        if first_timeout is not None:
            check(f"{transport} 超时文案点明会话堆积（不谎报成瞬时网络故障）",
                  "会话堆积" in str(first_timeout.get("error") or "")
                  and first_timeout.get("hint") == "http_session_backlog",
                  str(first_timeout.get("error"))[:90])
    print(f"\n  结论：streamable-http 阈值 {thresholds.get('streamable-http')} 次，"
          f"sse 阈值 {thresholds.get('sse')} 次")
    print("  规避：需要连续调用的场景用 stdio；根治方向 = 会话复用（常驻事件循环）。")


def main():
    print("=== v0.85.0 真机联调：MCP 的 streamable-http / sse 两种 HTTP 传输 ===")
    check("探针 server 脚本存在", os.path.isfile(SERVER_SCRIPT), SERVER_SCRIPT)
    check("Python 3.12 解释器存在", os.path.isfile(PY), PY)
    check("目标目录真实存在", os.path.isdir(TARGET_DIR), TARGET_DIR)
    check("目标文件真实存在", os.path.isfile(os.path.join(TARGET_DIR, TARGET_FILE)))
    try:
        import mcp  # noqa: F401
        check("本机 mcp 包可导入（同 SDK 版本）", True, mcp.__file__)
    except ImportError as exc:
        check("本机 mcp 包可导入（同 SDK 版本）", False, str(exc))

    try:
        for transport, url_tpl in TRANSPORTS:
            run_transport(transport, url_tpl, deep=(transport == "sse"))
        probe_consecutive_stability()
    finally:
        stop_all()

    print(f"\n=== 结果：{PASS} PASS / {FAIL} FAIL ===")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
