"""MCP 客户端（v0.83.0）：把外部 MCP server 的工具动态挂进小伴工具面。

设计要点（与项目安全铁律一致）：
- 官方 MCP SDK（mcp==1.26.0，与本机 browser-use 配套），支持 stdio / streamable-http / sse 三种传输。
- 本模块是**纯逻辑、无 Qt 依赖**：配置解析、工具发现、调用、命名空间都是可单测的纯函数/可注入对象。
- 真正的 SDK 网络 I/O 通过 ``transport_factory`` 注入；生产默认用 ``_sdk_transport``（较快路径用独立线程
  anyio.run 起事件循环，绝不在 Qt 主线程跑 loop）。测试可注入假 transport，不依赖真网络。
- 工具名统一前缀 ``mcp__{server}__{tool}``，避免与内置 103 个工具撞名；反查严格、server 未配置即拒绝。
- 工具发现是只读的；调用可能有副作用——由调用方（ai_client）接线成 high 风险动作走确认闸门，
  本模块只负责"发出调用并如实回传结果"，绝不自动重试。
- 超时/崩溃/未配置一律返回结构化 ``{"ok": False, "error": ...}``，绝不把异常抛进 agent 循环。

配置示例（config.json 的 mcp 段，默认关闭、无 server）：
    "mcp": {
        "enabled": false,
        "servers": {
            "fs": {"transport": "stdio", "command": "npx",
                   "args": ["-y", "@modelcontextprotocol/server-filesystem", "D:\\\\notes"],
                   "env": {}, "cwd": "", "timeout": 20},
            "remote": {"transport": "streamable-http", "url": "https://example.com/mcp",
                       "headers": {}, "timeout": 20}
        }
    }
"""

import atexit
import json
import os
import re
import sys
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

# SDK 可能未安装（源码树直接跑、或打包遗漏）——导入失败时降级为不可用，不影响主程序启动。
try:
    from mcp import ClientSession, StdioServerParameters  # noqa: F401
    from mcp.client.stdio import stdio_client  # noqa: F401
    _SDK_AVAILABLE = True
    _SDK_IMPORT_ERROR = ""
except Exception as _exc:  # pragma: no cover - 环境相关
    ClientSession = None  # type: ignore
    StdioServerParameters = None  # type: ignore
    stdio_client = None  # type: ignore
    _SDK_AVAILABLE = False
    _SDK_IMPORT_ERROR = f"{type(_exc).__name__}: {_exc}"  # type: ignore


TOOL_PREFIX = "mcp__"
_VALID_TRANSPORTS = frozenset({"stdio", "streamable-http", "sse"})
_DEFAULT_TIMEOUT = 20
_MAX_TIMEOUT = 120
_MAX_SERVERS = 20
_MAX_TOOLS = 100
# server 名只允许安全字符（作为工具名前缀、文件路径片段），杜绝注入。
_SAFE_NAME = __import__("re").compile(r"^[A-Za-z][A-Za-z0-9_-]{0,39}$")


def sdk_available() -> bool:
    return _SDK_AVAILABLE


def sdk_status() -> str:
    return "ok" if _SDK_AVAILABLE else ("unavailable: " + _SDK_IMPORT_ERROR)


def mcp_enabled(config: dict) -> bool:
    mcp_cfg = (config or {}).get("mcp") or {}
    return bool(mcp_cfg.get("enabled", False)) if isinstance(mcp_cfg, dict) else False


def parse_servers(config: dict) -> Dict[str, dict]:
    """从配置里解析出合法的 server 表。非法项静默跳过（配置是用户手改的，不让它搞崩主程序）。"""
    mcp_cfg = (config or {}).get("mcp") or {}
    if not isinstance(mcp_cfg, dict):
        return {}
    raw = mcp_cfg.get("servers") or {}
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, dict] = {}
    for name, spec in raw.items():
        if len(out) >= _MAX_SERVERS:
            break
        if not isinstance(name, str) or not _SAFE_NAME.match(name):
            continue
        if not isinstance(spec, dict):
            continue
        transport = str(spec.get("transport") or "stdio").strip()
        if transport not in _VALID_TRANSPORTS:
            continue
        clean: Dict[str, Any] = {"transport": transport}
        try:
            timeout = int(spec.get("timeout", _DEFAULT_TIMEOUT))
        except (TypeError, ValueError):
            timeout = _DEFAULT_TIMEOUT
        clean["timeout"] = max(1, min(timeout, _MAX_TIMEOUT))
        if transport == "stdio":
            command = spec.get("command")
            if not isinstance(command, str) or not command.strip():
                continue
            # 禁止 shell 语义：command 必须是单个可执行名/路径，参数走 args 列表。
            if any(ch in command for ch in ("&", "|", ";", "\n", "\r", "`")):
                continue
            args = spec.get("args") or []
            if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                continue
            clean["command"] = command.strip()
            clean["args"] = list(args)
            env = spec.get("env") or {}
            clean["env"] = {str(k): str(v) for k, v in env.items()} if isinstance(env, dict) else {}
            cwd = spec.get("cwd")
            clean["cwd"] = str(cwd) if isinstance(cwd, str) and cwd.strip() else ""
        else:
            url = spec.get("url")
            if not isinstance(url, str) or not url.strip():
                continue
            clean["url"] = url.strip()
            headers = spec.get("headers") or {}
            clean["headers"] = {str(k): str(v) for k, v in headers.items()} if isinstance(headers, dict) else {}
        out[name] = clean
    return out


def qualified_name(server: str, tool: str) -> str:
    return f"{TOOL_PREFIX}{server}__{tool}"


def parse_qualified(name: str) -> Optional[Tuple[str, str]]:
    """'mcp__fs__read_file' -> ('fs','read_file')；非 MCP 名返回 None。"""
    if not isinstance(name, str) or not name.startswith(TOOL_PREFIX):
        return None
    rest = name[len(TOOL_PREFIX):]
    if "__" not in rest:
        return None
    server, tool = rest.split("__", 1)
    if not server or not tool or not _SAFE_NAME.match(server):
        return None
    return server, tool


def sanitize_tool_schema(server: str, raw_tool: Any) -> Optional[dict]:
    """把 MCP Tool 转成 OpenAI function schema（复用项目 _tool 约定：additionalProperties=False）。

    不信任外部 inputSchema：强制 type=object、properties 必须是 dict、required 必须是字符串列表。
    """
    name = getattr(raw_tool, "name", None)
    if not isinstance(name, str) or not name:
        return None
    schema = getattr(raw_tool, "inputSchema", None)
    if not isinstance(schema, dict):
        schema = {}
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        properties = {}
    required = schema.get("required")
    if not isinstance(required, list):
        required = []
    required = [str(r) for r in required if isinstance(r, str)]
    description = getattr(raw_tool, "description", None) or ""
    description = str(description)[:1000]
    return {
        "type": "function",
        "function": {
            "name": qualified_name(server, name),
            "description": f"[MCP:{server}] {description}".strip(),
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


def _content_to_text(result: Any) -> Tuple[str, bool]:
    """把 CallToolResult 归一成 (文本, isError)。纯函数，便于测试。"""
    is_error = bool(getattr(result, "isError", False))
    chunks: List[str] = []
    for item in (getattr(result, "content", None) or []):
        ctype = getattr(item, "type", "text")
        text = getattr(item, "text", None)
        if text is not None:
            chunks.append(str(text))
        elif ctype == "resource":
            resource = getattr(item, "resource", None)
            uri = getattr(resource, "uri", "") if resource is not None else ""
            chunks.append(f"[resource:{uri}]")
        else:
            chunks.append(f"[{ctype}]")
    return "\n".join(chunks), is_error


# ---------------------------------------------------------------------------
# SDK transport：async 工作流 + 同步桥
# ---------------------------------------------------------------------------

def _build_call_result(server: str, tool: str, result: Any) -> dict:
    """把 CallToolResult 归一成调用结果 dict（复用/非复用两条路径共用）。

    失败时 error 必须非空：部分 server 只把原因写在 content 里、甚至什么都不写，
    此时若 error 留空，用户和日志都只能看到「调用失败」四个字，查不到原因
    （v0.86.0 E2E 抓到：read_file 报错但 err 为空串）。
    """
    text, is_error = _content_to_text(result)
    value: Dict[str, Any] = {
        "ok": not is_error,
        "tool": qualified_name(server, tool),
        "text": text,
        "isError": is_error,
    }
    if is_error:
        reason = (text or "").strip()
        value["error"] = f"MCP 工具返回错误：{reason}" if reason else \
            "MCP 工具返回错误（server 未提供错误文本）"
    return value


async def _async_discover(server: str, spec: dict) -> List[dict]:
    """在一个 MCP server 上发现工具（只读）。返回 sanitize 后的 function schema 列表。"""
    async with _async_session(server, spec) as session:
        result = await session.list_tools()
        specs: List[dict] = []
        for raw in (getattr(result, "tools", None) or []):
            if len(specs) >= _MAX_TOOLS:
                break
            cleaned = sanitize_tool_schema(server, raw)
            if cleaned is not None:
                specs.append(cleaned)
        return specs


async def _async_call(server: str, spec: dict, tool: str, arguments: dict) -> dict:
    async with _async_session(server, spec) as session:
        result = await session.call_tool(tool, arguments or {})
        return _build_call_result(server, tool, result)


class _AsyncSessionCtx:
    """把 stdio/http/sse 三种 async context manager 统一成一个 async with 上下文。"""

    def __init__(self, server: str, spec: dict):
        self.server = server
        self.spec = spec
        self._cm = None
        self.session = None

    async def __aenter__(self):
        transport = self.spec["transport"]
        timeout = self.spec.get("timeout", _DEFAULT_TIMEOUT)
        if transport == "stdio":
            params = StdioServerParameters(
                command=self.spec["command"],
                args=self.spec.get("args", []),
                env=self.spec.get("env", {}),
                cwd=self.spec.get("cwd") or None,
            )
            errlog = _server_errlog(self.server)
            if errlog is not None:
                try:
                    import time as _time
                    # v0.86.1：分段标记 + launch 行一次性写出并 flush。标记必须打在这里：
                    # launch 是 stdio 生命周期的天然起点，读取侧据此只取本 server 最后一段。
                    errlog.write("%s\n[%s] launch server=%s cmd=%r args=%r cwd=%r\n" % (
                        _server_mark(self.server), _time.strftime("%H:%M:%S"), self.server,
                        params.command, params.args, params.cwd))
                    errlog.flush()
                except Exception:
                    pass
                self._cm = stdio_client(params, errlog=errlog)
            else:
                self._cm = stdio_client(params)
            read, write = await self._cm.__aenter__()
        elif transport == "streamable-http":
            from mcp.client.streamable_http import streamablehttp_client
            self._cm = streamablehttp_client(
                self.spec["url"], headers=self.spec.get("headers") or None, timeout=timeout,
            )
            read, write, _get_session_id = await self._cm.__aenter__()
        else:  # sse
            from mcp.client.sse import sse_client
            self._cm = sse_client(
                self.spec["url"], headers=self.spec.get("headers") or None, timeout=timeout,
            )
            read, write = await self._cm.__aenter__()
        self.session = ClientSession(read, write)
        await self.session.__aenter__()
        await self.session.initialize()
        return self.session

    async def __aexit__(self, exc_type, exc, tb):
        try:
            if self.session is not None:
                await self.session.__aexit__(exc_type, exc, tb)
        finally:
            if self._cm is not None:
                await self._cm.__aexit__(exc_type, exc, tb)
        return False


def _async_session(server: str, spec: dict):
    return _AsyncSessionCtx(server, spec)


def _describe_exception(exc: BaseException) -> str:
    """把异常展开成可读字符串，不丢 asyncio.ExceptionGroup 的子异常。

    str(ExceptionGroup) 只给「unhandled errors in a TaskGroup (N sub-exception)」，
    真正的根因在 .exceptions 里。外部 MCP server 的 stdio/http 握手失败常以
    ExceptionGroup 形式冒出来，不展开就永远看不到真因（v0.85.1 真机踩坑）。
    """
    lines = [f"{type(exc).__name__}: {exc}"]
    subs = getattr(exc, "exceptions", None)
    if isinstance(subs, (list, tuple)) and subs:
        for sub in subs:
            lines.append("  └─ " + _describe_exception(sub))
    cause = getattr(exc, "__cause__", None)
    if cause is not None and cause is not exc:
        lines.append("  ══ cause: " + _describe_exception(cause))
    return "\n".join(lines)


def _log_discover_failure(server: str, exc: BaseException) -> None:
    """MCP 发现失败写 app.log（不打断主流程，但留下诊断证据）。

    旧实现静默吞掉 discover 失败，导致 EXE 里「MCP 工具凭空消失」时无法定位根因
    （v0.85.2 真机踩坑：工具列表里一个 mcp__ 工具都没有，但 app.log 空）。
    """
    try:
        import logging
        logging.getLogger("ai_desktop_pet.swallowed").warning(
            "MCP discover 失败 server=%s sdk=%s err=%s",
            server, sdk_status(), _describe_exception(exc),
        )
    except Exception:
        pass


def _base_dir() -> str:
    """EXE 打包后返回 exe 所在目录，源码树返回项目根——诊断文件落这里，便于回捞。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app/mcp_client.py → 项目根


_ERRLOG_LOCK = threading.Lock()
_ERRLOG_HANDLES: Dict[str, Any] = {}
_ERRLOG_NAME = "mcp_server_stderr.log"

# v0.86.1：stderr 落盘文件是**所有 server 共用一个**（stdio 的 npx/node 报错要能被回捞），
# 但读回来附到错误信息里时**必须按 server 分段**——否则 A server 调用失败，
# 附上的可能是最后写入者 B server 的 stderr，真机排障被直接带偏（本轮实测踩到）。
# 每条写入前打一行分段标记，读取时只取本 server 最后一段。
_ERRLOG_MARK = "[server=%s]"
_ERRLOG_MARK_RE = re.compile(r"^\[server=.*?\]\s*$", re.M)


def _server_mark(server: str) -> str:
    return _ERRLOG_MARK % server


def _extract_server_section(data: str, server: str) -> str:
    """从共用 errlog 全文里取出**该 server 最后一段**。

    分段依据是 `_server_mark(server)` 独占一行（前后可有空白）。
    找不到该 server 的任何标记时返回空串——绝不退化成「把别人的日志当自己的」。
    """
    if not data:
        return ""
    marks = list(_ERRLOG_MARK_RE.finditer(data))
    if not marks:
        return ""
    want = _server_mark(server).strip()
    chunks: Dict[str, str] = {}
    for i, match in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(data)
        body = data[match.end():end]
        chunks[match.group(0).strip()] = body          # 同一 server 多段时保留最后一段
    return (chunks.get(want) or "").strip()


def _server_errlog(server: str):
    """打开/复用 server stderr 落盘文件，让 EXE 里 npx/node 的真实报错可见。

    mcp SDK 的 stdio_client 默认把 server stderr 写到 sys.stderr；PyInstaller windowed
    EXE 的 sys.stderr 可能是 None，真机「McpError: Connection closed」就是因此看不到 server
    为什么退出（v0.85.3 真机踩坑）。这里显式落盘到 exe 目录 mcp_server_stderr.log。

    v0.86.1：文件仍是所有 stdio server 共用一个（便于一次性回捞）。分段标记**不在这里打**，
    而是每次进程真正 launch 时打（见 `_AsyncSessionCtx.__aenter__`）——launch 是 stdio
    生命周期的天然起点，标记落在这里才能保证「每次新进程都切新段」。
    """
    try:
        with _ERRLOG_LOCK:
            handle = _ERRLOG_HANDLES.get(server)
            if handle is not None and not handle.closed:
                return handle
            handle = open(os.path.join(_base_dir(), _ERRLOG_NAME),
                          "a", encoding="utf-8", errors="replace")
            _ERRLOG_HANDLES[server] = handle
            return handle
    except Exception:
        return None


def _log_call_failure(server: str, tool: str, value: dict) -> None:
    """MCP 调用失败写 app.log（call 路径，之前只记 discover 失败，call 失败无痕）。"""
    try:
        import logging
        logging.getLogger("ai_desktop_pet.swallowed").warning(
            "MCP 调用失败 server=%s tool=%s err=%s",
            server, tool, str((value or {}).get("error") or "")[:500],
        )
    except Exception:
        pass


def _tail_server_stderr(server: str, limit: int = 900) -> str:
    """读**指定 server** 的 stderr 尾部，附到错误信息里让真机自解释（无需回捞文件）。

    v0.86.1：必须按 server 取段。旧实现读整个共用文件的尾部，于是 httpdocs 调用失败时
    附上的可能是最后写入者（如 stdio 的 docs）的报错——排障方向直接被带偏（实测踩到）。
    """
    try:
        path = os.path.join(_base_dir(), _ERRLOG_NAME)
        if not os.path.exists(path):
            return ""
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            data = handle.read()
        section = _extract_server_section(data, server)
        if not section:
            return ""
        return section[-limit:].strip()
    except Exception:
        return ""


def _timeout_result(timeout: int) -> Dict[str, Any]:
    """统一超时返回：请求可能已提交，远端仍可能完成——绝不谎报成「没执行」。

    v1.0.9（审核报告 P2）：超时只说明**本地没等到回执**，不说明远端没做事。
    cancel() 是尽力清理（anyio#1011 已知限制），外部写入可能仍会落地。
    文案必须把这件事说透，否则用户看到「超时」会以为没生效、再点一次确认，
    同一个外部操作就执行了两遍。这里只改文案与状态传递，不自动重试、不自动核对：
    外部工具没有统一的只读核对接口，盲目核对同样可能触发副作用。
    """
    return {
        "ok": False,
        "error": (
            f"MCP server 调用超时（{timeout}s）："
            "请求可能已提交，远端仍可能完成；不要直接重试，先核对结果"
        ),
        "timeout": True,
    }


def _run_in_thread(coro_factory: Callable, timeout: int) -> Any:
    """独立线程里 anyio.run(coro_factory())，主线程 join 等待。绝不在 Qt 主线程跑 loop。

    v0.85 及更早的路径（每次调用新建事件循环 + 新建会话）。v0.86.0 起默认走会话复用
    （_session_pool），本函数保留为 reuse_sessions=false 的回退路径与对照实现。

    返回 coro 的结果；超时/异常返回结构化错误 dict，不抛异常。
    """
    import anyio
    box: Dict[str, Any] = {}

    def worker():
        try:
            box["value"] = anyio.run(lambda: coro_factory())
        except BaseException as exc:  # noqa: BLE001 - 外部 server 什么都可能抛
            box["error"] = _describe_exception(exc)

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        return _timeout_result(timeout)
    if "error" in box:
        return {"ok": False, "error": "MCP server 调用失败：" + box["error"]}
    return box.get("value")


# ---------------------------------------------------------------------------
# 会话复用（v0.86.0）：同一 server 的多次调用共用一个已初始化会话
# ---------------------------------------------------------------------------
#
# 为什么需要：
#   1. stdio：旧实现每次调用都起一个新的 npx 进程并重新握手（实测冷启动 ~2.3s）。
#      enable_mcp 每轮对话都会 discover，等于每轮都白付一次冷启动。
#   2. streamable-http / sse：两类传输都是**有状态会话**，旧实现每次调用新建会话，
#      server 端会话只增不减——实测 streamable-http 约第 3 次、sse 约第 6 次调用起
#      全部超时且重试无效（v0.85.0 实测）。会话复用时同一会话反复用，不再堆积。
#
# 实现约束（anyio）：async context manager 必须在**创建它的同一个 task** 内 enter/exit。
# 因此每个 server 的会话由一个常驻 task 持有：task 内 `async with 会话` 进入后挂起，
# 主线程通过 portal.call 在同一事件循环里发起 list_tools / call_tool，关闭时唤醒 task
# 让它自己走 __aexit__（不 cancel，避免清理被取消打断导致 npx 子进程残留）。
#
# 安全：本模块仍**绝不自动重试**。会话断掉（如 server 进程崩）只如实报错并丢弃该会话，
# 下一次调用自然重建；有副作用的调用绝不会因为"重连"被静默执行两遍。

_SESSION_LOST_MARKERS = (
    "connection closed", "closedresourceerror", "brokenresourceerror",
    "endofstream", "connection reset", "connection aborted",
)


def session_reuse_enabled(config: dict) -> bool:
    """会话复用开关（默认开）。某个 server 不兼容常驻会话时可整体回退。"""
    mcp_cfg = (config or {}).get("mcp") or {}
    if not isinstance(mcp_cfg, dict):
        return False
    return bool(mcp_cfg.get("reuse_sessions", True))


def _looks_like_session_lost(text: str) -> bool:
    """粗判错误是否属于"会话已死"（连接断/管道关），用于丢弃坏会话。

    只做**丢弃**决策，绝不据此自动重试——重试有副作用的外部调用可能造成重复执行。
    """
    low = str(text or "").lower()
    return any(marker in low for marker in _SESSION_LOST_MARKERS)


class _SessionHolder:
    """持有一个 server 的常驻会话（其 async with 活在 portal 的一个专属 task 里）。"""

    def __init__(self, portal, server: str, spec: dict):
        self.portal = portal
        self.server = server
        self.spec = spec
        self.session = None
        self.error: Optional[str] = None
        self._ready = threading.Event()   # 会话就绪（或建失败）
        self._armed = threading.Event()   # _run 里 stop 事件已创建
        self._stop = None
        self._future = None

    # -- 生命周期 ---------------------------------------------------------
    def start(self, timeout: int) -> Optional[str]:
        """在 portal 里起常驻 task 并等会话就绪。返回 None 表示成功，否则错误文本。"""
        self._future = self.portal.start_task_soon(self._run)
        if not self._ready.wait(max(1, timeout)):
            self.close(timeout=2)
            return f"MCP server 会话建立超时（{timeout}s）"
        return self.error

    async def _run(self):
        import anyio
        stop = anyio.Event()
        self._stop = stop
        self._armed.set()
        try:
            async with _AsyncSessionCtx(self.server, self.spec) as session:
                self.session = session
                self._ready.set()
                await stop.wait()          # 挂起，直到主线程要求关闭
        except BaseException as exc:  # noqa: BLE001 - 外部 server 什么都可能抛
            detail = _describe_exception(exc)
            if not self._ready.is_set():
                self.error = detail          # 建会话阶段就失败：报给 acquire 的调用方
            else:
                _log_session_lost(self.server, exc)   # 用着用着断了：留证据
            self._ready.set()
        finally:
            self.session = None

    def alive(self) -> bool:
        return (self.session is not None and not self.error
                and self._future is not None and not self._future.done())

    def close(self, timeout: int = 5) -> None:
        """唤醒常驻 task 让它自己走 __aexit__（优先正常退出）。

        v0.92.0 修复：原来完全不 cancel，只覆盖了"会话已就绪、靠 stop 事件
        优雅关闭"这一种场景——如果握手阶段就卡死（_armed 等不到、或者等到了
        但 stop.set() 之后 _run 仍不返回，比如 server 的 initialize 握手迟迟
        不应答），这个 task 和它持有的子进程会永远留在后台事件循环里，既不
        会被清理也不会被回收。这里补一道最后手段：优雅关闭的等待都超时后，
        对 _future 调用 cancel()。

        如实说明局限（不夸大这个修复的效果）：anyio 自己有一个已知 issue
        （agronholm/anyio#1011）承认 BlockingPortal.start_task_soon() 返回的
        Future 调用 cancel() 有时不会真正取消底层协程——这不是本项目能在
        应用层完全解决的问题。调用 cancel() 仍然比完全不调用好（多数正常
        场景下能生效），但不能保证"握手卡死"这类场景下 100% 回收资源，这里
        如实记录而不是假装已经彻底修复。
        """
        if self._future is None:
            return
        try:
            if self._armed.wait(max(1, timeout)) and self._stop is not None:
                self.portal.call(self._stop.set)
        except Exception:
            pass
        try:
            self._future.result(timeout)
        except BaseException:  # noqa: BLE001 - 关闭失败不影响主程序
            # 优雅关闭没在超时内完成——尽力 cancel 一次，即使 anyio 不保证
            # 一定生效（见上方 docstring），也好过完全不做任何清理尝试。
            try:
                self._future.cancel()
            except Exception:
                pass
        self.session = None


class _SessionPool:
    """按 server 缓存常驻会话；所有 server 共享一个后台事件循环线程。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._portal_cm = None
        self._portal = None
        self._holders: Dict[str, _SessionHolder] = {}
        # v0.92.0 修复：按 server 的建连锁，见 acquire() 的详细说明。
        self._build_locks: Dict[str, threading.Lock] = {}

    # -- portal -----------------------------------------------------------
    def _ensure_portal(self):
        with self._lock:
            if self._portal is None:
                from anyio.from_thread import start_blocking_portal
                self._portal_cm = start_blocking_portal(backend="asyncio")
                self._portal = self._portal_cm.__enter__()
            return self._portal

    def _build_lock_for(self, server: str) -> threading.Lock:
        with self._lock:
            lock = self._build_locks.get(server)
            if lock is None:
                lock = threading.Lock()
                self._build_locks[server] = lock
            return lock

    # -- 取会话 -----------------------------------------------------------
    def acquire(self, server: str, spec: dict, timeout: int):
        """取一个可用会话。返回 (session, None) 或 (None, 错误文本)。

        已有存活会话直接复用；坏会话先丢弃再重建。

        v0.92.0 修复并发竞态：原来"查 holder → 判断是否存活 → 建新 holder →
        写回 _holders"这几步之间没有互斥，两个线程几乎同时对同一个 server
        调用 acquire 时都会看到 holder 为空（或都判坏），都各自起一个新的
        _SessionHolder（及其子进程/常驻任务），最后只有一个被写进
        _holders，另一个新建的会话直接被丢弃、从未 close()，造成泄漏。

        这里用「按 server 的建连锁」而不是用 self._lock 整段加锁——后者会让
        不同 server 的 acquire 互相阻塞（self._lock 只保护 _holders 字典的
        读写，不该用来串行化"建连"这个可能耗时的操作）；按 server 分锁后，
        同一个 server 的并发 acquire 会被正确串行化（第二个线程等第一个
        线程建好后直接复用，不会重新建一次），不同 server 互不影响。
        """
        portal = self._ensure_portal()
        with self._lock:
            holder = self._holders.get(server)
        if holder is not None and holder.alive():
            return holder.session, None
        build_lock = self._build_lock_for(server)
        with build_lock:
            # 拿到建连锁后重新检查一次——可能在等锁期间，另一个线程已经
            # 把这个 server 的会话建好了，这时直接复用，不重复建。
            with self._lock:
                holder = self._holders.get(server)
            if holder is not None and holder.alive():
                return holder.session, None
            if holder is not None:
                # 坏会话（断连/崩溃）：先正规关闭再重建，绝不直接复用。
                holder.close(timeout=3)
                with self._lock:
                    self._holders.pop(server, None)
            fresh = _SessionHolder(portal, server, spec)
            err = fresh.start(timeout)
            if err:
                fresh.close(timeout=2)
                return None, err
            with self._lock:
                self._holders[server] = fresh
            return fresh.session, None

    def drop(self, server: str) -> None:
        """丢弃某 server 的会话（下次调用重建）。用于检测到会话级错误时。"""
        with self._lock:
            holder = self._holders.pop(server, None)
        if holder is not None:
            holder.close(timeout=3)

    def invalidate_specs(self, servers: Dict[str, dict]) -> None:
        """配置里的 server 定义变了就丢掉对应会话，避免用旧参数继续跑。"""
        with self._lock:
            stale = [name for name, holder in self._holders.items()
                     if servers.get(name) != holder.spec]
        for name in stale:
            self.drop(name)

    # -- 关闭 -------------------------------------------------------------
    def close_all(self, timeout: int = 5) -> None:
        """关闭所有会话与事件循环。

        注意：**不把池标记为永久关闭**。旧实现置 _closed=True 后整池不可再用，任何一次
        关闭（例如设置页关掉再打开 MCP、或测试里清场）都会让后续调用永久报
        「MCP 会话池已关闭」——这是 v0.86.0 自测抓到的真缺陷。关闭只是释放资源，
        下次 acquire 会重新起线程/portal（惰性重建），语义上等价于「重置」。
        """
        with self._lock:
            holders = list(self._holders.items())
            self._holders.clear()
            portal_cm = self._portal_cm
            self._portal = None
            self._portal_cm = None
        for _name, holder in holders:
            holder.close(timeout=timeout)
        if portal_cm is not None:
            try:
                portal_cm.__exit__(None, None, None)
            except BaseException:  # noqa: BLE001 - 退出阶段不抛
                pass


_POOL = _SessionPool()


def shutdown_sessions() -> None:
    """关闭所有常驻会话与后台事件循环（程序退出时调用，避免 npx 子进程残留）。"""
    try:
        _POOL.close_all()
    except BaseException:  # noqa: BLE001
        pass


atexit.register(shutdown_sessions)


def _log_session_lost(server: str, exc: BaseException) -> None:
    """常驻会话中途断掉时留证据（复用模式下必须能查"为什么这个会话死了"）。"""
    try:
        import logging
        logging.getLogger("ai_desktop_pet.swallowed").warning(
            "MCP 会话中断 server=%s err=%s", server, _describe_exception(exc),
        )
    except Exception:
        pass


def _run_in_pool(coro_factory: Callable, timeout: int) -> Any:
    """在常驻 portal 的事件循环里跑协程，带超时。返回 coro 结果或结构化错误 dict。

    v0.92.0 修复：超时分支原来只把超时结果返回给调用方，从未对 future 调用
    cancel()——一个握手卡死或单次调用异常慢的外部 server，会让这个任务和它
    持有的子进程永远留在后台事件循环里。这里补一次 cancel() 作为尽力清理；
    和 _SessionHolder.close() 同样的局限（anyio#1011 已知 issue，不保证
    100% 生效），如实记录，不是本项目能在应用层完全解决的问题。
    """
    try:
        portal = _POOL._ensure_portal()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "MCP 事件循环启动失败：" + _describe_exception(exc)}
    future = portal.start_task_soon(coro_factory)
    try:
        return future.result(timeout)
    except TimeoutError:
        if future.done():
            raise
        try:
            future.cancel()
        except Exception:
            pass
        return _timeout_result(timeout)
    except BaseException as exc:  # noqa: BLE001 - 外部 server 什么都可能抛
        return {"ok": False, "error": "MCP server 调用失败：" + _describe_exception(exc)}


async def _pool_discover(session, server: str) -> List[dict]:
    """在已建立的会话上发现工具（复用路径）。"""
    result = await session.list_tools()
    specs: List[dict] = []
    for raw in (getattr(result, "tools", None) or []):
        if len(specs) >= _MAX_TOOLS:
            break
        cleaned = sanitize_tool_schema(server, raw)
        if cleaned is not None:
            specs.append(cleaned)
    return specs


async def _pool_call(session, server: str, tool: str, arguments: dict) -> dict:
    """在已建立的会话上调用工具（复用路径）。"""
    result = await session.call_tool(tool, arguments or {})
    return _build_call_result(server, tool, result)


def _discover_via_pool(server: str, spec: dict) -> Any:
    """复用会话发现工具：取会话 → 在常驻 loop 里 list_tools。"""
    session, err = _POOL.acquire(server, spec, spec["timeout"])
    if err:
        return {"ok": False, "error": err}
    return _run_in_pool(lambda: _pool_discover(session, server), spec["timeout"])


def _call_via_pool(server: str, spec: dict, tool: str, arguments: dict) -> Any:
    """复用会话调用工具：取会话 → 在常驻 loop 里 call_tool。"""
    session, err = _POOL.acquire(server, spec, spec["timeout"])
    if err:
        return {"ok": False, "error": err}
    return _run_in_pool(lambda: _pool_call(session, server, tool, arguments), spec["timeout"])


def discover_tools(config: dict, transport_factory=None) -> List[dict]:
    """发现所有已启用 server 的工具，返回可直接并进模型 tools 列表的 function schema。

    transport_factory(server, spec, op, payload) -> Any 可注入用于测试；缺省走真 SDK 同步桥。
    """
    if not mcp_enabled(config):
        return []
    servers = parse_servers(config)
    if not servers:
        return []
    if not _SDK_AVAILABLE and transport_factory is None:
        return []
    reuse = session_reuse_enabled(config) and transport_factory is None
    if reuse:
        _POOL.invalidate_specs(servers)
    all_specs: List[dict] = []
    for name, spec in servers.items():
        try:
            if transport_factory is not None:
                value = transport_factory(name, spec, "discover", {})
            elif reuse:
                value = _discover_via_pool(name, spec)
            else:
                value = _run_in_thread(
                    lambda s=name, sp=spec: _async_discover(s, sp), spec["timeout"]
                )
        except Exception as exc:
            _log_discover_failure(name, exc)
            value = None  # 一个 server 挂了不影响其它工具面和主程序
        if isinstance(value, list):
            all_specs.extend(value)
        elif value is not None:
            # 超时/失败返回 dict（不抛异常），也要留证据
            _log_discover_failure(
                name, RuntimeError(str((value or {}).get("error") or "discover 返回非列表"))
            )
    return all_specs[:_MAX_TOOLS]


def call_tool(config: dict, name: str, arguments: dict, transport_factory=None) -> dict:
    """调用一个 MCP 工具。name 必须是 mcp__{server}__{tool} 且 server 在配置中存在。"""
    parsed = parse_qualified(name)
    if parsed is None:
        return {"ok": False, "error": f"非法 MCP 工具名：{name}"}
    server, tool = parsed
    if not mcp_enabled(config):
        return {"ok": False, "error": "MCP 未启用"}
    servers = parse_servers(config)
    spec = servers.get(server)
    if spec is None:
        return {"ok": False, "error": f"MCP server 未配置或非法：{server}"}
    if not isinstance(arguments, dict):
        return {"ok": False, "error": "工具参数必须是 JSON 对象"}
    try:
        if transport_factory is not None:
            value = transport_factory(server, spec, "call", {"tool": tool, "arguments": arguments})
        else:
            if not _SDK_AVAILABLE:
                return {"ok": False, "error": "MCP SDK 不可用：" + sdk_status()}
            if session_reuse_enabled(config):
                value = _call_via_pool(server, spec, tool, arguments)
            else:
                value = _run_in_thread(
                    lambda s=server, sp=spec, t=tool, a=arguments: _async_call(s, sp, t, a),
                    spec["timeout"],
                )
    except Exception as exc:
        _log_call_failure(server, tool, {"error": _describe_exception(exc)})
        return {"ok": False, "error": f"MCP 调用异常：{_describe_exception(exc)}"}
    if isinstance(value, dict):
        if value.get("ok") is False:
            _log_call_failure(server, tool, value)
            # 会话级错误（连接断/管道关）：丢弃坏会话，下次调用自然重建。
            # 绝不在此重试——有副作用的外部调用重试可能被执行两遍。
            if _looks_like_session_lost(str(value.get("error") or "")):
                _POOL.drop(server)
            tail = _tail_server_stderr(server)
            if tail and "[server stderr" not in str(value.get("error")):
                value = dict(value)
                value["error"] = str(value.get("error") or "") + \
                    "\n[server stderr 尾部，帮助定位 npx/node 真实报错]\n" + tail
        return _annotate_http_timeout(spec, value)
    _log_call_failure(server, tool, {"error": "MCP 调用返回了非法结果"})
    return {"ok": False, "error": "MCP 调用返回了非法结果"}


def _annotate_http_timeout(spec: dict, value: dict) -> dict:
    """HTTP 传输（streamable-http / sse）的超时要写清它是什么性质，不谎报成瞬时网络故障。

    v0.86.0 起默认复用会话，v0.85.0 实测的「每次新建会话导致 server 端会话堆积、
    第 3/6 次调用起必然超时」这条链路已经不存在。现在 HTTP 超时只可能是：
      - server 端响应慢或网络真的不通；
      - 常驻会话已被 server 断开，本次调用没能在超时内重建。
    因此文案要点明「重试前先确认 server 是否还活着」，而不是含糊地让人反复点确认。
    stdio 每次调用起独立进程/复用本地会话，语义不同，故不加此提示。
    """
    if not (isinstance(value, dict) and value.get("timeout")):
        return value
    if str((spec or {}).get("transport") or "") not in ("streamable-http", "sse"):
        return value
    value = dict(value)
    base = str(value.get("error") or "")
    value["error"] = (
        base + "（该 server 走 HTTP 传输：可能是 server 端响应慢/网络不通，"
        "也可能是常驻会话已被服务端断开；重试前建议先确认该 server 是否仍可访问）"
    )
    value["hint"] = "http_timeout"
    return value
