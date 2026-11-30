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

import json
import os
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
        text, is_error = _content_to_text(result)
        return {
            "ok": not is_error,
            "tool": qualified_name(server, tool),
            "text": text,
            "isError": is_error,
        }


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
                    errlog.write("[%s] launch server=%s cmd=%r args=%r cwd=%r\n" % (
                        _time.strftime("%H:%M:%S"), self.server,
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


def _server_errlog(server: str):
    """打开/复用 server stderr 落盘文件，让 EXE 里 npx/node 的真实报错可见。

    mcp SDK 的 stdio_client 默认把 server stderr 写到 sys.stderr；PyInstaller windowed
    EXE 的 sys.stderr 可能是 None，真机「McpError: Connection closed」就是因此看不到 server
    为什么退出（v0.85.3 真机踩坑）。这里显式落盘到 exe 目录 mcp_server_stderr.log。
    """
    try:
        with _ERRLOG_LOCK:
            handle = _ERRLOG_HANDLES.get(server)
            if handle is not None and not handle.closed:
                return handle
            handle = open(os.path.join(_base_dir(), "mcp_server_stderr.log"),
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


def _tail_server_stderr(limit: int = 900) -> str:
    """读 server stderr 落盘文件尾部，附到错误信息里让真机自解释（无需回捞文件）。"""
    try:
        path = os.path.join(_base_dir(), "mcp_server_stderr.log")
        if not os.path.exists(path):
            return ""
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            data = handle.read()
        return data[-limit:].strip()
    except Exception:
        return ""


def _run_in_thread(coro_factory: Callable, timeout: int) -> Any:
    """独立线程里 anyio.run(coro_factory())，主线程 join 等待。绝不在 Qt 主线程跑 loop。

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
        return {"ok": False, "error": f"MCP server 调用超时（{timeout}s）", "timeout": True}
    if "error" in box:
        return {"ok": False, "error": "MCP server 调用失败：" + box["error"]}
    return box.get("value")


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
    all_specs: List[dict] = []
    for name, spec in servers.items():
        try:
            if transport_factory is not None:
                value = transport_factory(name, spec, "discover", {})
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
            # _run_in_thread 超时/失败返回 dict（不抛异常），也要留证据
            _log_discover_failure(
                name, RuntimeError(str((value or {}).get("error") or "discover 返回非列表"))
            )
        # 失败不中断：一个 server 挂了不影响其它工具面和主程序，但写 app.log 留证据。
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
            tail = _tail_server_stderr()
            if tail and "[server stderr" not in str(value.get("error")):
                value = dict(value)
                value["error"] = str(value.get("error") or "") + \
                    "\n[server stderr 尾部，帮助定位 npx/node 真实报错]\n" + tail
        return _annotate_http_timeout(spec, value)
    _log_call_failure(server, tool, {"error": "MCP 调用返回了非法结果"})
    return {"ok": False, "error": "MCP 调用返回了非法结果"}


def _annotate_http_timeout(spec: dict, value: dict) -> dict:
    """HTTP 传输（streamable-http / sse）的超时要写清根因，不谎报成瞬时网络故障。

    本仓库 call_tool 每次都新建会话，而 HTTP 两类传输都是有状态会话，server 端会话会
    堆积：实测 streamable-http 约第 3 次调用起、sse 约第 6 次调用起全部超时，重试无效。
    用户看到这种超时，需要知道它「重试没用」，而不是傻等或反复点确认。
    stdio 每次都新建 server 进程、生命周期与调用绑定，不堆积，故不加此提示。
    """
    if not (isinstance(value, dict) and value.get("timeout")):
        return value
    if str((spec or {}).get("transport") or "") not in ("streamable-http", "sse"):
        return value
    value = dict(value)
    base = str(value.get("error") or "")
    value["error"] = (
        base + "（该 server 走 HTTP 有状态会话，会话堆积不是瞬时网络故障、重试无效；"
        "建议改用 stdio 传输，或重启小伴后再试）"
    )
    value["hint"] = "http_session_backlog"
    return value
