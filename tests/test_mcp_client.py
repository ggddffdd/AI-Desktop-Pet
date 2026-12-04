"""v0.83.0 MCP 客户端 + 工具动态挂载的判据测试。

覆盖：配置解析/命名空间/工具 schema 清洗/调用降级/动态注册/确认闸门接线/降级不污染。
真 SDK 端到端（stdio 握手发现调用）见 tools/e2e_v083_live.py，不在单测里跑外部进程。
"""
import json
import sys
import threading
import unittest
from unittest.mock import patch

from app import capabilities, mcp_bridge, mcp_client
from app.brain import prompts
from app import config as config_mod


def _cfg(enabled=True, servers=None):
    return {"mcp": {"enabled": enabled, "servers": servers if servers is not None else {}}}


def _stdio(name="srv", tool="ping"):
    return {name: {"transport": "stdio", "command": "python", "args": ["-c", "pass"], "timeout": 20}}


class FakeTool:
    def __init__(self, name, description="", schema=None):
        self.name = name
        self.description = description
        self.inputSchema = schema if schema is not None else {"type": "object", "properties": {}, "required": []}


class McpConfigTests(unittest.TestCase):
    def test_default_disabled(self):
        self.assertFalse(mcp_client.mcp_enabled(_cfg(enabled=False)))
        # 开关打开但没有 server 时，mcp_enabled 只看开关；discover 结果为空由下方判据覆盖。
        self.assertTrue(mcp_client.mcp_enabled(_cfg(enabled=True)))
        self.assertEqual(mcp_client.discover_tools(_cfg(enabled=True)), [])
        loaded = config_mod.load()
        self.assertFalse(mcp_client.mcp_enabled(loaded))
        self.assertIn("mcp", config_mod._SECTION_KEYS)

    def test_parse_servers_valid_and_invalid(self):
        cfg = _cfg(servers={
            "good": {"transport": "stdio", "command": "npx", "args": ["-y", "x"]},
            "bad_name!": {"transport": "stdio", "command": "npx"},
            "bad_transport": {"transport": "telnet", "command": "npx"},
            "shell_injection": {"transport": "stdio", "command": "npx & calc"},
            "no_command": {"transport": "stdio"},
            "http": {"transport": "sse", "url": "https://example.com/mcp", "headers": {"X": "1"}},
        })
        servers = mcp_client.parse_servers(cfg)
        self.assertIn("good", servers)
        self.assertIn("http", servers)
        self.assertEqual(servers["http"]["transport"], "sse")
        for bad in ("bad_name!", "bad_transport", "shell_injection", "no_command"):
            self.assertNotIn(bad, servers)

    def test_timeout_bounded(self):
        servers = mcp_client.parse_servers(_cfg(servers={"s": {
            "transport": "stdio", "command": "x", "timeout": 99999,
        }}))
        self.assertEqual(servers["s"]["timeout"], mcp_client._MAX_TIMEOUT)
        servers = mcp_client.parse_servers(_cfg(servers={"s": {
            "transport": "stdio", "command": "x", "timeout": "bad",
        }}))
        self.assertEqual(servers["s"]["timeout"], mcp_client._DEFAULT_TIMEOUT)


class McpNamespaceTests(unittest.TestCase):
    def test_qualified_roundtrip(self):
        self.assertEqual(mcp_client.qualified_name("fs", "read_file"), "mcp__fs__read_file")
        self.assertEqual(mcp_client.parse_qualified("mcp__fs__read_file"), ("fs", "read_file"))
        self.assertEqual(mcp_client.parse_qualified("mcp__fs__a__b"), ("fs", "a__b"))

    def test_parse_rejects_bad(self):
        for bad in ("open_app", "mcp__", "mcp__fs", "mcp__bad!name__x", "mcp____x", None, 123):
            self.assertIsNone(mcp_client.parse_qualified(bad))

    def test_label_for_mcp_tool(self):
        self.assertEqual(prompts.tool_label("mcp__fs__read_file"), "外部工具 fs.read_file")
        self.assertEqual(prompts.tool_label("open_app"), prompts.TOOL_LABELS["open_app"])

    def test_display_name_for_confirm_label(self):
        # 确认框展示的可读名：去 mcp__ 前缀；拆不出来时如实退回原名，绝不猜。
        self.assertEqual(mcp_bridge._mcp_display("mcp__fs__read_file"), "fs.read_file")
        self.assertEqual(mcp_bridge._mcp_display("mcp__docs__list_directory"), "docs.list_directory")
        self.assertEqual(mcp_bridge._mcp_display("open_app"), "open_app")
        self.assertEqual(mcp_bridge._mcp_display("mcp__"), "mcp__")

    def test_preview_truncates_long_args(self):
        long = mcp_bridge._mcp_preview({"text": "x" * 500})
        self.assertLess(len(long), 500)
        self.assertTrue(long.endswith("…"))


class McpSchemaTests(unittest.TestCase):
    def test_sanitize_adds_prefix_and_closes_schema(self):
        tool = FakeTool("read", "Read a file", {
            "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"],
        })
        spec = mcp_client.sanitize_tool_schema("fs", tool)
        fn = spec["function"]
        self.assertEqual(fn["name"], "mcp__fs__read")
        self.assertIn("[MCP:fs]", fn["description"])
        self.assertFalse(fn["parameters"]["additionalProperties"])
        self.assertEqual(fn["parameters"]["required"], ["path"])

    def test_sanitize_rejects_malformed_schema(self):
        spec = mcp_client.sanitize_tool_schema("fs", FakeTool("bad", schema={"type": "array", "properties": 5, "required": "x"}))
        params = spec["function"]["parameters"]
        self.assertEqual(params["properties"], {})
        self.assertEqual(params["required"], [])
        self.assertIsNone(mcp_client.sanitize_tool_schema("fs", FakeTool("")))


class McpDegradeTests(unittest.TestCase):
    def test_call_rejects_unconfigured_and_disabled(self):
        r = mcp_client.call_tool({"mcp": {"enabled": False}}, "mcp__srv__x", {})
        self.assertFalse(r["ok"])
        self.assertIn("未启用", r["error"])
        r = mcp_client.call_tool(_cfg(servers=_stdio()), "not_mcp", {})
        self.assertFalse(r["ok"])
        r = mcp_client.call_tool(_cfg(servers=_stdio()), "mcp__ghost__x", {})
        self.assertFalse(r["ok"])
        self.assertIn("未配置", r["error"])

    def test_injected_transport_discover_and_call(self):
        cfg = _cfg(servers=_stdio())
        def factory(name, spec, op, payload):
            if op == "discover":
                return [mcp_client.sanitize_tool_schema("srv", FakeTool("ping", "ping"))]
            if op == "call":
                return {"ok": True, "tool": payload["tool"], "text": "pong", "isError": False}
            return None
        specs = mcp_client.discover_tools(cfg, transport_factory=factory)
        self.assertEqual(len(specs), 1)
        self.assertEqual(specs[0]["function"]["name"], "mcp__srv__ping")
        r = mcp_client.call_tool(cfg, "mcp__srv__ping", {}, transport_factory=factory)
        self.assertTrue(r["ok"])
        self.assertEqual(r["text"], "pong")

    def test_discover_failure_does_not_raise(self):
        cfg = _cfg(servers=_stdio())
        def boom(name, spec, op, payload):
            raise RuntimeError("server down")
        self.assertEqual(mcp_client.discover_tools(cfg, transport_factory=boom), [])
        r = mcp_client.call_tool(cfg, "mcp__srv__ping", {}, transport_factory=boom)
        self.assertFalse(r["ok"])

    def test_content_to_text(self):
        class Res:
            isError = True
            class C:
                type = "text"
                text = "oops"
            content = [C()]
        text, is_err = mcp_client._content_to_text(Res())
        self.assertTrue(is_err)
        self.assertEqual(text, "oops")

    def test_error_with_text_keeps_reason(self):
        """isError=True 且 content 有文本：error 必须带出该原因，不能只留「调用失败」。"""
        class Res:
            isError = True
            class C:
                type = "text"
                text = "Access denied: path outside allowed roots"
            content = [C()]
        value = mcp_client._build_call_result("docs", "read_file", Res())
        self.assertFalse(value["ok"])
        self.assertIn("Access denied", value["error"])

    def test_error_without_text_still_has_error(self):
        """isError=True 且 content 为空：error 也必须非空（v0.86.0 E2E 抓到 err 为空串）。"""
        class Res:
            isError = True
            content = []
        value = mcp_client._build_call_result("docs", "read_file", Res())
        self.assertFalse(value["ok"])
        self.assertTrue(value["error"].strip())
        self.assertIn("未提供错误文本", value["error"])

    def test_success_has_no_error_key(self):
        class Res:
            isError = False
            class C:
                type = "text"
                text = "[FILE] a.md"
            content = [C()]
        value = mcp_client._build_call_result("docs", "list_directory", Res())
        self.assertTrue(value["ok"])
        self.assertNotIn("error", value)


def _http(name="srv", transport="streamable-http"):
    return {name: {"transport": transport, "url": f"http://127.0.0.1:1/{transport}",
                   "headers": {}, "timeout": 10}}


_TIMEOUT_RESULT = {"ok": False, "error": "MCP server 调用超时（10s）", "timeout": True}


class McpHttpTimeoutHintTests(unittest.TestCase):
    """HTTP 两类传输的超时要如实说明性质（不谎报成瞬时网络故障，也不谎称能靠重试解决）。"""

    def _call(self, transport, result):
        servers = _http(transport=transport)
        def factory(name, spec, op, payload):
            return result if op == "call" else []
        return mcp_client.call_tool(_cfg(servers=servers), "mcp__srv__x", {},
                                    transport_factory=factory)

    def test_streamable_http_timeout_annotated(self):
        r = self._call("streamable-http", dict(_TIMEOUT_RESULT))
        self.assertFalse(r["ok"])
        self.assertIn("HTTP 传输", r["error"])
        self.assertEqual(r["hint"], "http_timeout")
        self.assertIn("MCP server 调用超时（10s）", r["error"])

    def test_timeout_wording_says_remote_may_have_committed(self):
        """v1.0.9：超时只说明本地没等到回执，文案必须说清远端可能已完成。"""
        r = mcp_client._timeout_result(10)
        self.assertIs(r["timeout"], True)
        self.assertIn("请求可能已提交", r["error"])
        self.assertIn("远端仍可能完成", r["error"])
        self.assertIn("不要直接重试", r["error"])
        self.assertIn("先核对结果", r["error"])

    def test_both_timeout_paths_share_same_wording(self):
        """线程回退与常驻会话两条超时路径都不能退回旧含糊文案。"""
        self.assertIn("请求可能已提交", mcp_client._timeout_result(20)["error"])
        # _run_in_thread 是 reuse_sessions=false 的回退路径；用确定会超时的协程，
        # 不用 0.001s 赌线程启动延迟（那样是 race，测试会 intermittently 绿）。
        import anyio
        def slow():
            async def _wait():
                await anyio.sleep(0.2)
            return _wait()
        r = mcp_client._run_in_thread(slow, 0.01)
        self.assertTrue(r.get("timeout"))
        self.assertIn("请求可能已提交", r["error"])

    def test_pool_timeout_path_uses_same_wording(self):
        """默认会话复用路径（_run_in_pool）也必须说清远端可能已提交。"""
        from unittest.mock import patch
        class _Future:
            def result(self, timeout):
                raise TimeoutError()
            def done(self):
                return False
            def cancel(self):
                return True
        class _Portal:
            def start_task_soon(self, coro_factory):
                return _Future()
        with patch.object(mcp_client._POOL, "_ensure_portal", return_value=_Portal()):
            r = mcp_client._run_in_pool(lambda: None, 5)
        self.assertTrue(r["timeout"])
        self.assertIn("请求可能已提交", r["error"])
        self.assertIn("不要直接重试", r["error"])

    def test_sse_timeout_annotated(self):
        r = self._call("sse", dict(_TIMEOUT_RESULT))
        self.assertIn("HTTP 传输", r["error"])
        self.assertEqual(r["hint"], "http_timeout")

    def test_stdio_timeout_stays_plain(self):
        def factory(name, spec, op, payload):
            return dict(_TIMEOUT_RESULT) if op == "call" else []
        r = mcp_client.call_tool(_cfg(servers=_stdio()), "mcp__srv__ping", {},
                                transport_factory=factory)
        self.assertFalse(r["ok"])
        self.assertNotIn("HTTP 传输", r["error"])
        self.assertNotIn("hint", r)

    def test_successful_call_not_annotated(self):
        ok = {"ok": True, "tool": "mcp__srv__x", "text": "pong", "isError": False}
        r = self._call("streamable-http", dict(ok))
        self.assertTrue(r["ok"])
        self.assertNotIn("HTTP 传输", r.get("error", ""))
        self.assertNotIn("hint", r)

    def test_non_timeout_error_not_annotated(self):
        r = self._call("streamable-http", {"ok": False, "error": "MCP 调用返回了非法结果"})
        self.assertNotIn("HTTP 传输", r["error"])
        self.assertNotIn("hint", r)


class McpBridgeTests(unittest.TestCase):
    def tearDown(self):
        mcp_bridge.unregister_mcp_tools()

    def _factory(self):
        def factory(name, spec, op, payload):
            if op == "discover":
                return [mcp_client.sanitize_tool_schema("srv", FakeTool("ping", "ping"))]
            return {"ok": True, "tool": payload["tool"], "text": "pong", "isError": False}
        return factory

    def test_enable_registers_high_risk_action(self):
        cfg = _cfg(servers=_stdio())
        added = mcp_bridge.enable_mcp(cfg, transport_factory=self._factory())
        self.assertIn("mcp__srv__ping", added)
        self.assertIn("mcp__srv__ping", capabilities.action_names())
        self.assertTrue(capabilities.is_high_risk("mcp__srv__ping"))
        self.assertIn("mcp__srv__ping", capabilities.high_risk_names())
        self.assertFalse(capabilities.has_undo("mcp__srv__ping"))  # 外部工具不谎报可撤销

    def test_validate_and_revalidate_label(self):
        cfg = _cfg(servers=_stdio())
        mcp_bridge.enable_mcp(cfg, transport_factory=self._factory())
        label, value = capabilities.validate("mcp__srv__ping", {"a": 1})
        self.assertIn("外部工具", label)
        self.assertIn("a", label)
        self.assertEqual(value, {"a": 1})
        # 确认框是用户直接看到的地方：不得暴露带 mcp__ 前缀的内部工具名，
        # 必须给出可读名（srv.ping），与 prompts.tool_label 的风格一致。
        self.assertNotIn("mcp__", label)
        self.assertIn("srv.ping", label)
        label2, value2 = capabilities.revalidate("mcp__srv__ping", {"a": 1})
        self.assertEqual(value2, {"a": 1})
        self.assertNotIn("mcp__", label2)
        self.assertIn("srv.ping", label2)

    def test_visible_tool_specs_merge(self):
        cfg = _cfg(servers=_stdio())
        mcp_bridge.enable_mcp(cfg, transport_factory=self._factory())
        base = [t for t in prompts.TOOLS]
        merged = mcp_bridge.visible_tool_specs(base)
        names = [t["function"]["name"] for t in merged]
        self.assertIn("mcp__srv__ping", names)
        self.assertEqual(len(merged), len(base) + 1)
        self.assertEqual(len(base), len(prompts.TOOLS))  # 不修改原列表

    def test_high_risk_names_includes_registry_only_tool(self):
        # 一条只在注册表、不在静态 _ACTION_META 的 high 工具；high_risk_names 必须
        # 读注册表并入它（trust.py 的 HIGH_RISK_ACTIONS 代理依赖此行为）。
        registry = capabilities.registry()
        probe = "mcp__regonly__probe"
        try:
            cap = capabilities.Capability(
                name=probe, risk="high", scope_kind="mcp",
                tool={"type": "function", "function": {"name": probe, "description": "", "parameters": {}}},
            )
            registry.register(cap)
            self.assertIn(probe, capabilities.high_risk_names())
        finally:
            registry._capabilities.pop(probe, None)

    def test_unregister_is_idempotent_and_clean(self):
        cfg = _cfg(servers=_stdio())
        mcp_bridge.enable_mcp(cfg, transport_factory=self._factory())
        self.assertTrue(mcp_bridge.is_mcp_tool("mcp__srv__ping"))
        mcp_bridge.unregister_mcp_tools()
        mcp_bridge.unregister_mcp_tools()
        self.assertNotIn("mcp__srv__ping", capabilities.action_names())
        self.assertNotIn("mcp__srv__ping", capabilities.high_risk_names())
        self.assertEqual(mcp_bridge.registered_mcp_names(), [])

    def test_disabled_mounts_nothing(self):
        cfg = _cfg(enabled=False, servers=_stdio())
        self.assertEqual(mcp_bridge.enable_mcp(cfg, transport_factory=self._factory()), [])
        self.assertEqual(mcp_bridge.registered_mcp_names(), [])

    def test_is_mcp_tool(self):
        self.assertTrue(mcp_bridge.is_mcp_tool("mcp__srv__x"))
        self.assertFalse(mcp_bridge.is_mcp_tool("open_app"))
        self.assertFalse(mcp_bridge.is_mcp_tool(None))

    def test_discover_failure_keeps_existing_tools(self):
        # v0.85.3：discover 偶发失败（npx 抖动/超时）不得把已挂载的工具凭空清空。
        # 旧实现先 unregister 再 discover，一次失败就把工具全注销且不重注册。
        cfg = _cfg(servers=_stdio())
        mcp_bridge.enable_mcp(cfg, transport_factory=self._factory())  # 先成功挂载
        self.assertIn("mcp__srv__ping", capabilities.action_names())

        def empty_factory(name, spec, op, payload):
            if op == "discover":
                return []  # 模拟发现失败（无工具）
            return {"ok": True}

        added = mcp_bridge.enable_mcp(cfg, transport_factory=empty_factory)
        self.assertEqual(added, [])
        # 旧工具仍在：命令列表不得因为一次发现失败而清空
        self.assertIn("mcp__srv__ping", capabilities.action_names())
        mcp_bridge.unregister_mcp_tools()

    def test_discover_timeout_keeps_existing_tools(self):
        # _run_in_thread 超时返回 dict（不抛异常）的路径同样不得清空旧工具。
        cfg = _cfg(servers=_stdio())
        mcp_bridge.enable_mcp(cfg, transport_factory=self._factory())
        self.assertIn("mcp__srv__ping", capabilities.action_names())

        def timeout_factory(name, spec, op, payload):
            if op == "discover":
                return {"ok": False, "error": "MCP server 调用超时（120s）", "timeout": True}
            return {"ok": True}

        added = mcp_bridge.enable_mcp(cfg, transport_factory=timeout_factory)
        self.assertEqual(added, [])
        self.assertIn("mcp__srv__ping", capabilities.action_names())
        mcp_bridge.unregister_mcp_tools()


class McpSdkDegradeTests(unittest.TestCase):
    """SDK 导入失败时的降级文案必须如实记录真实错误，不能掩盖成 NameError。

    历史（v0.85.1，大哥真机启动即崩）：mcp_client.py 第 41 行 f-string 误写
    ``f"{type(_exc).__name__}: {exc}"``，而 except 绑定的是 ``_exc``，导致 SDK
    缺失时的真实 ImportError 被 NameError 覆盖，EXE 里直接崩栈、看不清根因。
    本测试用**子进程**模拟 mcp 导入抛错（pytest 的 import 缓存会干扰同进程
    reload 技巧），断言 _SDK_IMPORT_ERROR 记录的是真实错误类名、绝不含 NameError。
    """

    def test_degrade_records_real_error_not_nameerror(self):
        import os
        import subprocess

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        code = (
            "import sys, types\n"
            "fake = types.ModuleType('mcp')\n"
            "def boom(name): raise RuntimeError('boom-mcp-unavailable')\n"
            "fake.__getattr__ = boom\n"
            "for k in list(sys.modules):\n"
            "    if k == 'mcp' or k.startswith('mcp.'):\n"
            "        del sys.modules[k]\n"
            "sys.modules['mcp'] = fake\n"
            "import app.mcp_client as mc\n"
            "print('AVAIL', mc._SDK_AVAILABLE)\n"
            "print('ERR', repr(mc._SDK_IMPORT_ERROR))\n"
        )
        r = subprocess.run([sys.executable, "-c", code], capture_output=True,
                           text=True, cwd=root, timeout=60)
        out = r.stdout
        self.assertEqual(r.returncode, 0, out + r.stderr)
        self.assertIn("AVAIL False", out)
        self.assertIn("RuntimeError", out)
        # 关键判据：真实错误被如实记录，绝不掩盖成 NameError
        self.assertNotIn("NameError", out)

    def test_sdk_status_renders_when_degraded(self):
        saved_avail = mcp_client._SDK_AVAILABLE
        saved_err = mcp_client._SDK_IMPORT_ERROR
        try:
            mcp_client._SDK_AVAILABLE = False
            mcp_client._SDK_IMPORT_ERROR = "ModuleNotFoundError: No module named 'mcp'"
            self.assertFalse(mcp_client.sdk_available())
            st = mcp_client.sdk_status()
            self.assertIn("ModuleNotFoundError", st)
        finally:
            mcp_client._SDK_AVAILABLE = saved_avail
            mcp_client._SDK_IMPORT_ERROR = saved_err


class McpExceptionDescriptionTests(unittest.TestCase):
    """_describe_exception 必须展开 asyncio.ExceptionGroup 的子异常，不丢真因。"""

    def test_plain_exception(self):
        self.assertEqual(mcp_client._describe_exception(ValueError("bad")),
                         "ValueError: bad")

    def test_exceptiongroup_expands_children(self):
        # str(ExceptionGroup) 只给「unhandled errors in a TaskGroup (1 sub-exception)」
        exc = ExceptionGroup("group", [RuntimeError("real root cause")])
        text = mcp_client._describe_exception(exc)
        self.assertIn("ExceptionGroup", text)
        self.assertIn("real root cause", text)  # 子异常必须被展开，不能只给摘要
        self.assertNotEqual(text.strip(), "ExceptionGroup: unhandled errors in a TaskGroup (1 sub-exception)")

    def test_nested_exceptiongroup(self):
        inner = ExceptionGroup("inner", [OSError("deep error")])
        outer = ExceptionGroup("outer", [inner])
        text = mcp_client._describe_exception(outer)
        self.assertIn("deep error", text)

    def test_exceptiongroup_with_cause(self):
        cause = KeyError("missing key")
        exc = ExceptionGroup("group", [ValueError("child")])
        exc.__cause__ = cause
        text = mcp_client._describe_exception(exc)
        self.assertIn("missing key", text)


class McpSessionReuseTests(unittest.TestCase):
    """v0.86.0 会话复用：开关、坏会话判定、池生命周期。全部纯逻辑，不拉真 server。"""

    def test_reuse_enabled_by_default(self):
        self.assertTrue(mcp_client.session_reuse_enabled({"mcp": {"enabled": True}}))

    def test_reuse_can_be_disabled(self):
        cfg = {"mcp": {"enabled": True, "reuse_sessions": False}}
        self.assertFalse(mcp_client.session_reuse_enabled(cfg))

    def test_reuse_default_true_without_mcp_section(self):
        """mcp 段缺失时开关仍是默认 True；但 mcp_enabled 为 False，这条路实际不会被走到。"""
        self.assertTrue(mcp_client.session_reuse_enabled({}))
        self.assertTrue(mcp_client.session_reuse_enabled(None))
        self.assertFalse(mcp_client.mcp_enabled({}))

    def test_session_lost_markers_detected(self):
        for text in ("McpError: Connection closed",
                     "ClosedResourceError: closed",
                     "BrokenResourceError",
                     "EndOfStream",
                     "connection reset by peer"):
            self.assertTrue(mcp_client._looks_like_session_lost(text), text)

    def test_non_session_error_not_detected(self):
        for text in ("MCP server 调用超时（20s）", "工具参数必须是 JSON 对象", ""):
            self.assertFalse(mcp_client._looks_like_session_lost(text), text)

    def test_invalidate_specs_drops_only_changed(self):
        """配置里 server 定义变了才丢会话；未变的必须保留（否则每轮都重连）。"""
        pool = mcp_client._SessionPool()
        unchanged = {"transport": "stdio", "command": "x", "timeout": 20}
        changed_old = {"transport": "stdio", "command": "old", "timeout": 20}
        changed_new = {"transport": "stdio", "command": "new", "timeout": 20}
        pool._holders["keep"] = mcp_client._SessionHolder(None, "keep", unchanged)
        pool._holders["swap"] = mcp_client._SessionHolder(None, "swap", changed_old)
        pool.invalidate_specs({"keep": unchanged, "swap": changed_new})
        self.assertIn("keep", pool._holders)
        self.assertNotIn("swap", pool._holders)

    def test_close_all_is_idempotent(self):
        pool = mcp_client._SessionPool()
        pool.close_all(timeout=1)
        pool.close_all(timeout=1)  # 二次关闭不得抛
        self.assertIsNone(pool._portal)

    def test_pool_revives_after_close(self):
        """关闭只是释放资源，不是把池废掉——下次 acquire 必须能重建（自测抓到的真缺陷）。

        旧实现置 _closed=True 后所有调用永久报「MCP 会话池已关闭」，
        设置页关掉再开 MCP 就再也连不上。
        """
        pool = mcp_client._SessionPool()
        pool.close_all(timeout=1)
        self.assertIsNone(pool._portal)
        portal = pool._ensure_portal()
        self.assertIsNotNone(portal)
        pool.close_all(timeout=1)

    def test_acquire_concurrent_same_server_builds_only_one_session(self):
        """v0.92.0 修复并发竞态：原来两个线程几乎同时对同一个 server 调用
        acquire，都会看到 holder 为空，都各自建一个新会话——只有一个被写进
        _holders，另一个新建的会话直接丢弃、从未 close()，造成子进程/后台
        任务泄漏。这里让 start() 故意耗时，制造真实的竞争窗口。
        """
        pool = mcp_client._SessionPool()
        created = []
        closed = []
        build_delay = threading.Event()

        class SlowHolder:
            def __init__(self, portal, server, spec):
                self.server = server
                self.session = object()
                self._alive = True
                created.append(self)

            def alive(self):
                return self._alive

            def start(self, timeout):
                build_delay.wait(2)  # 等所有线程都进了竞争窗口再继续
                return None

            def close(self, timeout=5):
                self._alive = False
                closed.append(self)

        spec = {"transport": "stdio", "command": "x", "timeout": 5}
        results = []
        with patch.object(mcp_client, "_SessionHolder", SlowHolder), \
             patch.object(pool, "_ensure_portal", return_value=None):
            def worker():
                session, err = pool.acquire("same-server", spec, 5)
                results.append((session, err))

            threads = [threading.Thread(target=worker) for _ in range(8)]
            for t in threads:
                t.start()
            build_delay.set()  # 放行所有线程的 start()
            for t in threads:
                t.join(timeout=5)

        self.assertEqual(len(created), 1, "并发 acquire 只应该建一个会话，不是每个线程各建一个")
        self.assertEqual(len(closed), 0, "唯一建出来的会话不该被关闭")
        sessions = {s for s, _err in results if s is not None}
        self.assertEqual(len(sessions), 1, "所有线程应该拿到同一个 session 对象")

    def test_acquire_different_servers_not_serialized_by_same_lock(self):
        """按 server 分锁：不同 server 的建连锁是不同对象，不会互相阻塞。"""
        pool = mcp_client._SessionPool()
        lock_a = pool._build_lock_for("server-a")
        lock_b = pool._build_lock_for("server-b")
        self.assertIsNot(lock_a, lock_b)
        # 同一个 server 第二次取锁必须拿到同一个对象（否则并发保护失效）。
        self.assertIs(lock_a, pool._build_lock_for("server-a"))

    def test_run_in_pool_timeout_cancels_future(self):
        """v0.92.0 修复：_run_in_pool 调用超时后必须尝试 cancel() 底层任务，
        不能只把超时结果返回给调用方就不管了——否则握手卡死的 server 会让
        任务和子进程永久留在后台事件循环里。"""
        import concurrent.futures

        class FakeFuture:
            def __init__(self):
                self.cancel_called = False

            def result(self, timeout):
                raise TimeoutError()

            def done(self):
                return False

            def cancel(self):
                self.cancel_called = True

        fake_future = FakeFuture()
        fake_portal = type("P", (), {"start_task_soon": staticmethod(lambda f: fake_future)})()
        with patch.object(mcp_client._POOL, "_ensure_portal", return_value=fake_portal):
            result = mcp_client._run_in_pool(lambda: None, timeout=1)
        self.assertTrue(fake_future.cancel_called, "超时后必须调用 future.cancel()")
        self.assertFalse(result["ok"])
        self.assertTrue(result.get("timeout"))

    def test_session_holder_close_cancels_future_when_graceful_close_times_out(self):
        """v0.92.0 修复：_SessionHolder.close() 的优雅关闭（armed.wait + stop.set）
        超时后必须尝试 cancel() ——覆盖"握手阶段就卡死，_armed 永远等不到"
        这个之前完全没有兜底的场景。"""
        holder = mcp_client._SessionHolder(None, "test-server", {})
        cancel_called = []

        class FakeFuture:
            def result(self, timeout):
                raise TimeoutError()

            def cancel(self):
                cancel_called.append(True)

        holder._future = FakeFuture()
        # _armed 从未被 set（模拟握手阶段就卡死，_run 根本没走到 _armed.set()）。
        holder.close(timeout=0.1)
        self.assertTrue(cancel_called, "优雅关闭超时后必须调用 future.cancel()")


class McpStderrIsolationTests(unittest.TestCase):
    """v0.86.1：共用 errlog 必须按 server 分段，否则 A 失败会附上 B 的报错。

    真机现象（本轮实测）：httpdocs（HTTP server）调用失败时，错误里附的却是
    最后写入者 stdio docs 的 `launch server=docs cmd='npx' ...` —— 排障方向直接被带偏。
    """

    LOG = (
        "[server=alpha]\n"
        "[09:00:01] launch server=alpha cmd='npx' args=['a'] cwd=None\n"
        "alpha boom\n"
        "\n"
        "[server=beta]\n"
        "[09:00:02] launch server=beta cmd='npx' args=['b'] cwd=None\n"
        "beta boom\n"
    )

    def test_extract_picks_own_section(self):
        self.assertIn("alpha boom", mcp_client._extract_server_section(self.LOG, "alpha"))
        self.assertNotIn("beta boom", mcp_client._extract_server_section(self.LOG, "alpha"))
        self.assertIn("beta boom", mcp_client._extract_server_section(self.LOG, "beta"))
        self.assertNotIn("alpha boom", mcp_client._extract_server_section(self.LOG, "beta"))

    def test_extract_unknown_server_returns_empty(self):
        """没写过的 server 必须返回空串——绝不退化成「把别人的日志当自己的」。"""
        self.assertEqual(mcp_client._extract_server_section(self.LOG, "gamma"), "")

    def test_extract_legacy_log_without_marks_returns_empty(self):
        """v0.86.0 及更早的文件没有分段标记：宁可空着，也不能乱认。"""
        self.assertEqual(mcp_client._extract_server_section("plain legacy text", "alpha"), "")
        self.assertEqual(mcp_client._extract_server_section("", "alpha"), "")

    def test_extract_keeps_last_section_for_same_server(self):
        """同一 server 重启多次（复用关闭时每次调用都新起进程）：取最后一段。"""
        log = ("[server=alpha]\nfirst run error\n"
               "[server=alpha]\nsecond run error\n")
        got = mcp_client._extract_server_section(log, "alpha")
        self.assertIn("second run error", got)
        self.assertNotIn("first run error", got)

    def test_tail_reads_only_target_server(self):
        """_tail_server_stderr 必须传 server 且只回该 server 段（本轮修的核心行为）。"""
        import tempfile
        import os as _os
        tmp = tempfile.mkdtemp()
        path = _os.path.join(tmp, mcp_client._ERRLOG_NAME)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(self.LOG)
        old = mcp_client._base_dir
        mcp_client._base_dir = lambda: tmp
        try:
            beta_tail = mcp_client._tail_server_stderr("beta")
            self.assertIn("beta boom", beta_tail)
            self.assertNotIn("alpha boom", beta_tail)
            self.assertEqual(mcp_client._tail_server_stderr("gamma"), "")
        finally:
            mcp_client._base_dir = old
            try:
                _os.remove(path)
                _os.rmdir(tmp)
            except Exception:
                pass

    def test_tail_missing_file_returns_empty(self):
        old = mcp_client._base_dir
        mcp_client._base_dir = lambda: "Z:\\definitely-not-here"
        try:
            self.assertEqual(mcp_client._tail_server_stderr("alpha"), "")
        finally:
            mcp_client._base_dir = old


if __name__ == "__main__":
    unittest.main()
