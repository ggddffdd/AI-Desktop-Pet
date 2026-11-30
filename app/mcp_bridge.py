"""MCP 动态桥（v0.83.0）：把外部 MCP server 的工具挂进小伴的能力注册表。

接线策略（为什么这样设计）：
- 小伴内置 65 个动作走 capabilities.CapabilityRegistry，确认闸门/审计/撤销/熔断全套复用。
- MCP 工具同样注册成 Capability（risk=high、scope_kind=mcp），于是自动获得同一套高风险
  逐项确认、value_key 目标复核、RepeatBreaker、审计记账——不另起平行机制。
- 动态注册是**显式调用**（enable_mcp(config)），import 时不发生，故不影响任何
  import 时基线与数量断言；关掉 MCP / 换配置时 unregister_mcp_tools() 清理干净。
- 每轮暴露给模型的工具清单由 ai_client 调 visible_tool_specs() 现取（合并动态工具）。

安全边界：
- 只有 config.mcp.enabled=True 且 server 合法才挂载；默认全关 = 行为和 v0.82 完全一致。
- 全部 MCP 工具 risk=high，auto 档不豁免（main.py 的 is_high_risk 判据认注册表）。
- 不可撤销（undoable=False）：外部 server 没有统一的撤销语义，绝不谎报能撤销。
"""

import json
import threading
from typing import Any, Dict, List, Optional

from . import capabilities, mcp_client


_lock = threading.RLock()
_registered_names: List[str] = []


def _mcp_display(name):
    """确认框里的可读名：mcp__docs__list_directory → docs.list_directory。

    项目哲学是「绝不把内部工具名暴露给用户」（见 prompts.TOOL_LABELS 的注释），
    确认框是用户直接看到的地方，故展示 {server}.{tool} 而非带 mcp__ 前缀的内部名；
    拆不出来时如实退回原名，不猜。
    """
    parsed = mcp_client.parse_qualified(name)
    if parsed:
        server, tool = parsed
        return f"{server}.{tool}"
    return str(name)


def _mcp_preview(payload):
    """参数摘要：单行 JSON、超长明示截断。"""
    try:
        preview = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        preview = str(payload)
    if len(preview) > 400:
        preview = preview[:400] + "…"
    return preview


def _mcp_validate(name, arguments):
    """MCP 工具的参数校验：只需是 JSON 对象，label 展示参数摘要（确认框里可见）。"""
    if not isinstance(arguments, dict):
        raise ValueError("MCP 工具参数必须是 JSON 对象")
    return f"调用外部工具 {_mcp_display(name)}，参数：{_mcp_preview(arguments)}", dict(arguments)


def _mcp_revalidate(name, value):
    """确认后复核：MCP 没有可对齐的本地目标，如实返回当前值（value_key 比对不会漂移）。"""
    if not isinstance(value, dict):
        raise ValueError("MCP 工具参数必须是 JSON 对象")
    return f"调用外部工具 {_mcp_display(name)}，参数：{_mcp_preview(value)}", dict(value)


def _make_mcp_execute(config_holder: Dict[str, Any]):
    """执行闭包：从 holder 读最新 config（配置热更新），调用 mcp_client。"""
    def execute(name, value):
        return mcp_client.call_tool(config_holder.get("config") or {}, name, value)
    return execute


def _make_mcp_verify():
    def verify(name, value):
        # 调用结果自带 isError，如实归一：不做无法证明的"验证通过"。
        return None, "外部 MCP 工具无本地验证手段，以调用返回为准"
    return verify


def unregister_mcp_tools():
    """注销所有已注册的 MCP 工具（幂等）。关配置/换配置时调用。"""
    with _lock:
        registry = capabilities.registry()
        for name in _registered_names:
            registry._capabilities.pop(name, None)
            capabilities._ACTION_META.pop(name, None)
        _registered_names.clear()


def enable_mcp(config: dict, transport_factory=None) -> List[str]:
    """发现并挂载 MCP 工具。返回挂载的工具名列表（失败/未启用为空）。幂等。

    transport_factory 透传给 mcp_client.discover_tools（测试注入假 server 用）。
    """
    if not mcp_client.mcp_enabled(config):
        unregister_mcp_tools()
        return []
    # v0.85.3：先发现、成功后才替换。发现失败时保留已挂载的旧工具，绝不凭空清空。
    # 旧实现先 unregister 再 discover——一次 discover 抖动/超时（npx 冷启动、网络抖动）
    # 就把工具全注销且不重注册；而 ai_client 每轮对话都调本函数，丢一次后工具列表持续
    # 为空，用户看到「本轮没有任何 mcp__ 工具」（v0.85.2 真机踩坑）。
    specs = mcp_client.discover_tools(config, transport_factory=transport_factory)
    if not mcp_client.sdk_available() and transport_factory is None:
        return []
    if not specs:
        return []
    # 发现成功：用新结果替换旧的（配置变更时旧工具才会被真正清掉）
    unregister_mcp_tools()
    config_holder = {"config": config}
    registry = capabilities.registry()
    added: List[str] = []
    with _lock:
        for spec in specs:
            name = spec["function"]["name"]
            if not name.startswith(mcp_client.TOOL_PREFIX):
                continue
            if name in registry._capabilities:
                continue
            capability = capabilities.Capability(
                name=name,
                risk="high",           # 全部逐项确认（大哥拍板），auto 档不豁免
                scope_kind="mcp",
                tool=spec,
                undoable=False,        # 外部工具无统一撤销语义，绝不谎报
                validate=_mcp_validate,
                revalidate=_mcp_revalidate,
                execute=_make_mcp_execute(config_holder),
                verify=_make_mcp_verify(),
                undo=None,
            )
            registry.register(capability)
            capabilities._ACTION_META[name] = ("high", "mcp", False)
            _registered_names.append(name)
            added.append(name)
    return added


def is_mcp_tool(name: str) -> bool:
    return isinstance(name, str) and name.startswith(mcp_client.TOOL_PREFIX)


def visible_tool_specs(base_specs: List[dict]) -> List[dict]:
    """把动态 MCP 工具规格并入基础工具清单（用于每轮模型请求）。

    base_specs 通常是 select_tools() 的结果或 prompts.TOOLS。MCP 工具始终全量并入，
    不参与内置工具的领域裁剪（裁剪只针对内置面；外部工具由用户配置决定）。
    """
    with _lock:
        if not _registered_names:
            return list(base_specs)
        dynamic = []
        registry = capabilities.registry()
        for name in _registered_names:
            try:
                dynamic.append(registry.get(name).tool)
            except ValueError:
                continue
        return list(base_specs) + dynamic


def registered_mcp_names() -> List[str]:
    with _lock:
        return list(_registered_names)
