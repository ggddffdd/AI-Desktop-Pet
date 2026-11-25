"""v0.27.0 纯大脑转向：收回大脑工具面（先砍干活能力）双向判据。

定位：雪糕＝纯大脑，只负责思考、点名派活、收执验收、反馈＋系统维护。
亲自干活的手脚能力从大脑面向工具面（TOOLS / propose_plan enum）收回，
一律派给 Agent。**注册表与引擎完整保留**——delegate_gui 仍直调
actions.open_app / ui_actions.ui_fill 引擎函数，工作流/观察引擎与既有测试
不受影响。本测试双向验证：
  A 砍除面：27 个手脚工具不在大脑 TOOLS / enum；
  B 保留面：13 动作（派活4+维护6+感知3）+ 17 只读 = 30 大脑工具仍在；
  C 引擎留存：被砍工具仍在注册表、引擎可调用（surface-only cut，可逆）；
  D 纯大脑定位：SYSTEM_PROMPT 重写到位，派单/维护/感知话术保留。
"""
import os
import unittest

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
# 17 个只读感知/记忆/计划工具。
READONLY = frozenset({
    "get_system_status", "observe_screen", "get_active_window_text",
    "get_top_processes", "get_recent_fault_events", "get_startup_entries",
    "browser_read", "search_files", "read_document", "propose_plan",
    "remember_fact", "remember_project", "list_projects", "clipboard_read",
    "list_start_menu_apps", "scan_temp_cleanup", "agent_scan",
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

    def test_tools_count_is_30(self):
        # 13 动作 + 17 只读 = 30（原 57）。
        self.assertEqual(len(ai_client.TOOLS), 30)
        self.assertEqual(len(_tool_names(ai_client.TOOLS)), 30)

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


if __name__ == "__main__":
    unittest.main()