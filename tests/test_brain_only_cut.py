"""v0.27.0 纯大脑转向：收回大脑工具面（先砍干活能力）双向判据。

定位：雪糕＝纯大脑，只负责思考、点名派活、收执验收、反馈＋系统维护。
亲自干活的手脚能力从大脑面向工具面（TOOLS / propose_plan enum）收回，
一律派给 Agent。**注册表与引擎完整保留**——delegate_gui 仍直调
actions.open_app / ui_actions.ui_fill 引擎函数，工作流/观察引擎与既有测试
不受影响。本测试双向验证：
  A 砍除面：27 个手脚工具不在大脑 TOOLS / enum；
  B 保留面：13 动作（派活4+维护6+感知3）+ 19 只读 = 32 大脑工具仍在；
  C 引擎留存：被砍工具仍在注册表、引擎可调用（surface-only cut，可逆）；
  D 纯大脑定位：SYSTEM_PROMPT 重写到位，派单/维护/感知话术保留。
"""
import json
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import ai_client, capabilities

# 27 个被收回的「亲自干活」手脚工具。
CUT = frozenset({
    "open_website", "browser_navigate", "browser_click", "browser_fill",
    "clipboard_write", "start_menu_open", "window_control", "media_control",
    "open_app", "focus_app", "adjust_volume", "open_file", "type_text",
    "create_text_file", "append_text_file", "overwrite_text_file", "make_dir",
    "copy_file", "move_path", "delete_path", "xlsx_write_cells", "docx_write_text",
    "send_hotkey", "ui_click", "ui_select", "ui_fill", "mouse_click",
})
# 13 个保留动作：派活 4 + 系统维护 6 + 只读感知 3。
KEEP_ACTIONS = frozenset({
    "delegate_cli", "delegate_stop", "delegate_gui", "agent_register",
    "clean_temp_files", "end_process", "toggle_startup", "rebuild_index",
    "network_repair", "open_settings",
    "read_ui_tree", "diagnose_uia", "ui_read_control",
})
# 19 个只读感知/记忆/计划/名册工具。
READONLY = frozenset({
    "get_system_status", "maintenance_checkup", "observe_screen", "get_active_window_text",
    "get_top_processes", "get_recent_fault_events", "get_startup_entries",
    "browser_read", "search_files", "read_document", "propose_plan",
    "remember_fact", "remember_project", "list_projects", "clipboard_read",
    "list_start_menu_apps", "scan_temp_cleanup", "agent_scan", "list_agents",
})


def _tool_names(specs):
    return {item["function"]["name"] for item in specs}


class BrainSubsetTests(unittest.TestCase):
    """capabilities brain 子集助手：过滤正确、引擎留存。"""

    def test_cut_set_is_27_and_subset_of_registry(self):
        self.assertEqual(len(CUT), 27)
        self.assertEqual(capabilities._BRAIN_DISABLED_ACTIONS, CUT)
        self.assertTrue(CUT.issubset(capabilities.action_names()))

    def test_brain_action_names_is_exactly_13_keep(self):
        self.assertEqual(capabilities.brain_action_names(), KEEP_ACTIONS)
        self.assertEqual(len(capabilities.brain_action_names()), 13)

    def test_brain_action_names_equals_registry_minus_cut(self):
        self.assertEqual(
            capabilities.brain_action_names(),
            capabilities.action_names() - CUT,
        )

    def test_keep_and_cut_partition_registry(self):
        # 保留 13 + 砍 27 = 注册表 40，无交集、无遗漏。
        self.assertEqual(len(capabilities.action_names()), 40)
        self.assertFalse(KEEP_ACTIONS & CUT)
        self.assertEqual(KEEP_ACTIONS | CUT, capabilities.action_names())

    def test_is_brain_disabled(self):
        for name in CUT:
            self.assertTrue(capabilities.is_brain_disabled(name), name)
        for name in KEEP_ACTIONS:
            self.assertFalse(capabilities.is_brain_disabled(name), name)
        self.assertFalse(capabilities.is_brain_disabled("不存在的工具"))

    def test_brain_tool_specs_excludes_cut_and_keeps_order(self):
        specs = capabilities.brain_tool_specs()
        names = _tool_names(specs)
        self.assertEqual(names, KEEP_ACTIONS)
        self.assertFalse(names & CUT)
        # 顺序与注册表全集一致（只是剔除被砍项）。
        full_order = [s["function"]["name"] for s in capabilities.tool_specs()]
        brain_order = [s["function"]["name"] for s in specs]
        self.assertEqual(
            brain_order, [n for n in full_order if n not in CUT]
        )

    def test_engines_retained_for_cut_tools(self):
        # surface-only cut：被砍工具仍在注册表，引擎 validate 可调用（可逆）。
        for name in CUT:
            self.assertIn(name, capabilities.action_names())
            cap = capabilities.registry().get(name)
            self.assertTrue(callable(cap.validate), name)
            self.assertTrue(callable(cap.execute), name)

    def test_delegate_gui_internal_engines_retained(self):
        # delegate_gui 直调 open_app / ui_fill 引擎；砍大脑工具面不瘫 GUI 派单。
        self.assertIn("delegate_gui", capabilities.brain_action_names())
        for engine_name in ("open_app", "ui_fill"):
            self.assertIn(engine_name, capabilities.action_names())
            self.assertTrue(capabilities.is_brain_disabled(engine_name))
            self.assertTrue(callable(capabilities.registry().get(engine_name).execute))


class BrainToolSurfaceTests(unittest.TestCase):
    """ai_client 大脑工具面：TOOLS / propose_plan enum 收口。"""

    def test_tools_excludes_all_cut(self):
        names = _tool_names(ai_client.TOOLS)
        self.assertFalse(names & CUT, "被砍手脚工具不得出现在大脑 TOOLS")

    def test_tools_includes_keep_actions_and_readonly(self):
        names = _tool_names(ai_client.TOOLS)
        self.assertTrue(KEEP_ACTIONS.issubset(names))
        self.assertTrue(READONLY.issubset(names))

    def test_tools_count_is_32(self):
        # 13 动作 + 19 只读 = 32（v0.29.0 新增只读 maintenance_checkup）。
        self.assertEqual(len(ai_client.TOOLS), 32)
        self.assertEqual(len(_tool_names(ai_client.TOOLS)), 32)

    def test_propose_plan_enum_is_brain_only(self):
        spec = next(
            item for item in ai_client.TOOLS
            if item["function"]["name"] == "propose_plan"
        )
        enum = spec["function"]["parameters"]["properties"]["steps"]["items"]["properties"]["tool"]["enum"]
        self.assertEqual(enum, sorted(capabilities.brain_action_names()))
        self.assertFalse(set(enum) & CUT)

    def test_side_effect_tools_still_full_safety_net(self):
        # 有副作用重试安全网保持全集（引擎通用）：被砍工具仍标副作用，
        # 即便幻觉到达只读重试路径也绝不自动重放。
        self.assertTrue(CUT.issubset(ai_client.SIDE_EFFECT_TOOLS))
        self.assertIn("remember_fact", ai_client.SIDE_EFFECT_TOOLS)
        self.assertIn("remember_project", ai_client.SIDE_EFFECT_TOOLS)

    def test_readonly_sensing_all_present(self):
        names = _tool_names(ai_client.TOOLS)
        for name in READONLY:
            self.assertIn(name, names)


class PureBrainPromptTests(unittest.TestCase):
    """SYSTEM_PROMPT 纯大脑定位重写到位。"""

    def test_pure_brain_positioning(self):
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("纯大脑定位（v0.27.0）", p)
        self.assertIn("只负责思考、点名派活、收执验收、反馈，以及系统维护", p)
        self.assertIn("已从你这里收回，一律派给合适的 Agent 去做，绝不亲自动手", p)

    def test_help_user_think_through_dispatch(self):
        # 用户说不清的活，大脑帮他想清楚再派，而非自己干。
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("帮他想清楚", p)
        self.assertIn("澄清意图、拆解任务、拟好可直接派给 Agent 的提示词", p)

    def test_no_self_doing_work_guidance(self):
        p = ai_client.SYSTEM_PROMPT
        self.assertNotIn("必须调用 open_website 发起真实请求", p)
        self.assertNotIn("直接用 open_app 按应用名称打开", p)
        self.assertNotIn("才用 ui_click / ui_select / ui_fill", p)
        self.assertNotIn("才调用 create_text_file", p)

    def test_dispatch_maintenance_perception_retained(self):
        p = ai_client.SYSTEM_PROMPT
        for token in ("delegate_cli", "delegate_gui", "delegate_stop",
                      "clean_temp_files", "end_process", "network_repair",
                      "observe_screen", "read_ui_tree", "search_files"):
            self.assertIn(token, p)

    def test_safety_gates_not_relaxed(self):
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("安全闸门一条都不放宽", p)
        self.assertIn("绝不自动点发送", p)
        self.assertIn("绝不自动入册", p)
        self.assertIn("嘴炮铁律", p)


class BrainDisabledGuardTests(unittest.TestCase):
    """v0.27.1 硬拒幻觉守卫：被收回的手脚能力即使被模型幻觉调用也绝不自行执行。

    双向判据（改坏必红）：
      A 幻觉直调被砍动作 → 循环前置守卫硬拒（status=brain_disabled、
        side_effect=False、retryable=False、引导派单），action_requested 绝不触发；
      B propose_plan 含被砍步骤 → _prepare_plan 拒绝整份计划，plan_requested 绝不触发；
      C 保留动作仍正常执行（守卫不过度拦截）；
      D 引擎/注册表留存（delegate_gui 内部直调不受守卫影响）。
    """

    def _worker(self):
        return ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_steps": 4, "max_actions_per_step": 2}},
            [{"role": "user", "content": "测试"}],
        )

    @staticmethod
    def _tool_call(name, arguments=None, call_id="c1"):
        return {"id": call_id, "type": "function",
                "function": {"name": name,
                             "arguments": json.dumps(arguments or {}, ensure_ascii=False)}}

    @patch("app.ai_client.call_api")
    def test_hallucinated_cut_action_hard_rejected_no_execution(self, mock_api):
        mock_api.side_effect = [
            {"role": "assistant", "content": "",
             "tool_calls": [self._tool_call("open_app", {"app": "notepad"})]},
            {"role": "assistant", "content": "好的，我派给 Agent"},
        ]
        worker = self._worker()
        fired = []
        # 记录并立即放行：守卫正常时动作根本不触发（fired 保持空）；
        # 守卫被变异失效时动作会触发，放行让 worker 跑完从而快速判红（绝不挂起）。
        worker.action_requested.connect(
            lambda rid, name, args: (fired.append(name),
                                     worker.resolve_action(rid, True, "x", status="completed")))
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()

        self.assertEqual(fired, [], "被收回的动作绝不触发执行确认")
        self.assertEqual(ok, ["好的，我派给 Agent"], errors)
        tool_messages = [m for m in mock_api.call_args_list[1].args[1]
                         if m.get("role") == "tool"]
        payload = json.loads(tool_messages[0]["content"])
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["status"], "brain_disabled")
        self.assertFalse(payload["side_effect"])
        self.assertFalse(payload["retryable"])
        self.assertIn("派给", payload["error"])
        self.assertIn("delegate_cli", payload["error"])

    @patch("app.ai_client.call_api")
    def test_every_cut_action_hard_rejected(self, mock_api):
        #  representative 手脚动作（文件/浏览器/UI/键鼠）幻觉直调一律硬拒。
        for name, args in (("open_website", {"url": "https://example.com"}),
                           ("type_text", {"text": "x"}),
                           ("ui_click", {"title": "记事本", "locator": {"name": "保存"}}),
                           ("create_text_file", {"path": "C:/x/a.txt", "content": "hi"})):
            with self.subTest(name=name):
                mock_api.reset_mock()
                mock_api.side_effect = [
                    {"role": "assistant", "content": "",
                     "tool_calls": [self._tool_call(name, args)]},
                    {"role": "assistant", "content": "改派 Agent"},
                ]
                worker = self._worker()
                fired = []
                worker.action_requested.connect(
                    lambda rid, name, args: (fired.append(name),
                                             worker.resolve_action(rid, True, "x", status="completed")))
                worker.run()
                self.assertEqual(fired, [], name)
                payload = json.loads(
                    [m for m in mock_api.call_args_list[1].args[1]
                     if m.get("role") == "tool"][0]["content"])
                self.assertEqual(payload["status"], "brain_disabled", name)
                self.assertFalse(payload["side_effect"], name)

    @patch("app.ai_client.call_api")
    def test_cut_step_in_plan_rejected(self, mock_api):
        mock_api.side_effect = [
            {"role": "assistant", "content": "", "tool_calls": [self._tool_call(
                "propose_plan", {"title": "干活计划", "steps": [
                    {"tool": "open_app", "arguments": {"app": "notepad"}}]})]},
            {"role": "assistant", "content": "我重新拟派活计划"},
        ]
        worker = self._worker()
        plan_fired = []
        # 记录并立即批准：守卫正常时计划被拒、plan_requested 不触发（plan_fired 空）；
        # 守卫被变异失效时计划进入预览，批准让 worker 跑完从而快速判红（绝不挂起）。
        worker.plan_requested.connect(
            lambda rid, plan: (plan_fired.append(plan),
                               worker.resolve_plan(rid, True, "批准")))
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()

        self.assertEqual(plan_fired, [], "含被砍步骤的计划绝不进入批准预览")
        self.assertEqual(ok, ["我重新拟派活计划"], errors)
        payload = json.loads(
            [m for m in mock_api.call_args_list[1].args[1]
             if m.get("role") == "tool"][0]["content"])
        self.assertFalse(payload["ok"])
        self.assertIn("已从大脑收回", payload["error"])

    @patch("app.ai_client.call_api")
    def test_retained_action_still_executes(self, mock_api):
        # 守卫不过度拦截：保留的系统维护动作仍走正常执行确认。
        mock_api.side_effect = [
            {"role": "assistant", "content": "",
             "tool_calls": [self._tool_call("rebuild_index", {})]},
            {"role": "assistant", "content": "已重建索引"},
        ]
        worker = self._worker()
        fired = []
        worker.action_requested.connect(
            lambda rid, name, args: (fired.append(name),
                                     worker.resolve_action(rid, True, "已重建", status="completed")))
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()

        self.assertEqual(fired, ["rebuild_index"], "保留动作必须正常触发执行")
        self.assertEqual(ok, ["已重建索引"], errors)
        payload = json.loads(
            [m for m in mock_api.call_args_list[1].args[1]
             if m.get("role") == "tool"][0]["content"])
        self.assertTrue(payload["ok"])
        self.assertNotEqual(payload.get("status"), "brain_disabled")

    def test_guard_does_not_touch_engine_registry(self):
        # 守卫只在大脑面向边界（ChatWorker 循环 / _prepare_plan）；
        # 引擎与注册表完整保留，delegate_gui 内部直调 open_app/ui_fill 不受影响。
        for engine_name in ("open_app", "ui_fill", "type_text", "open_website"):
            self.assertTrue(capabilities.is_brain_disabled(engine_name))
            self.assertIn(engine_name, capabilities.action_names())
            self.assertTrue(callable(capabilities.registry().get(engine_name).execute))


if __name__ == "__main__":
    unittest.main()