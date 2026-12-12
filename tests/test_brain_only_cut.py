"""v0.33.0 系统级 AI：大脑工具面全开（派单降级为可选）双向判据。

定位演变：v0.27.0 曾把 27 项「亲手干活」能力从工具面收回（纯大脑），但派单链路
没跑通（审计零执行记录、名册只有 dsh），导致「大部分软件都控制不了」。v0.33.0
按大哥定调把收回集合清空＝全集回到大脑工具面，雪糕自己就能开软件 / 点按钮 /
填表 / 键鼠 / 文件办公；派单（delegate_*）保留为「需要专门 Agent 时」的可选项。

安全边界：解封只恢复「工具面可见性」，动作仍走正常 validate → policy → 确认
闸门；高危动作由 is_high_risk 独立判定（main.py 逐项弹窗、auto 档不豁免）。
本测试双向验证：
  A 全集面：40 个动作全部回到 brain_action_names / TOOLS（59 = 40 动作 + 19 只读）；
  B 派单面：delegate_* 仍在工具面（可选，不再唯一）；
  C 闸门面：高危动作仍 independent 判定、SIDE_EFFECT 安全网完整；
  D 定位面：SYSTEM_PROMPT 重写为「系统级 AI」，不再有「已收回/纯大脑」表述；
  E 执行面：v0.27.1 硬拒守卫随集合清空而失效——幻觉调用的干活动作正常走
    执行确认（不再 status=brain_disabled），保留动作照常执行。
"""
import json
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import ai_client, capabilities

# v0.27.0 曾被收回、v0.33.0 已解封的 27 项「亲手干活」工具。
UNLOCKED = frozenset({
    "open_website", "browser_navigate", "browser_click", "browser_fill",
    "clipboard_write", "start_menu_open", "window_control", "media_control",
    "open_app", "focus_app", "adjust_volume", "set_volume", "open_file", "type_text",
    "create_text_file", "append_text_file", "overwrite_text_file", "make_dir",
    "copy_file", "move_path", "delete_path", "xlsx_write_cells", "docx_write_text",
    "send_hotkey", "ui_click", "ui_select", "ui_fill", "mouse_click",
    "open_chat_conversation",  # v0.51.0：打开会话（写类：会点开）
    "search_chat_conversation",  # v0.61.0：搜索并打开会话（写类：会点开）
    "click_text_in_window",  # v0.62.0：看图点字一步式（写类：会点开）
    "mouse_scroll", "mouse_drag", "mouse_double_click", "mouse_right_click",  # v0.82.0 键鼠原语
    "create_docx", "create_xlsx", "create_pptx", "create_pdf",  # v0.84.0 从零新建四类文档
})
# 12 个派活 + 系统维护 + 只读界面动作（一直没被收回）。
ALWAYS_ON = frozenset({
    "delegate_cli", "delegate_stop", "delegate_gui", "agent_register",
    "clean_temp_files", "end_process", "toggle_startup", "rebuild_index",
    "network_repair", "sfc_scan", "firewall_rule_lookup", "open_settings",
    "set_power_plan",  # v0.63.0：切换电源计划（提权、高风险、逐项确认）
    "restart_service",  # v0.64.0：重启白名单服务（提权、高风险、逐项确认）
    "dism_scan",  # v0.66.0：DISM 组件存储只读扫描（提权、高风险、逐项确认）
    "edit_hosts",  # v0.67.0：编辑 hosts 文件（提权、高风险、可撤销）
    "empty_recycle_bin",  # v0.69.0：清空回收站（提权、高风险、不可撤销）
    "send_mail",  # v0.73.0：发送邮件（QQ 邮箱，高风险、不可撤销、不需要提权）
    "create_calendar_event",  # v0.74.0：新建日历日程（QQ 邮箱日历 CalDAV，高风险、不需要提权）
    "delete_calendar_event",  # v0.75.0：删除日历日程（QQ 邮箱日历 CalDAV DELETE，高风险、不可撤销）
    # v0.59.0：系统文件只读校验 + 防火墙规则按名查询（首个参数化提权任务）
    "read_ui_tree", "diagnose_uia", "ui_read_control",
    "find_text_on_screen",  # v0.50.0：画面文字定位（只读）
    # v0.34.0 BrowserSkill：新增 5 个写动作（只读 bsk_read 在 READONLY）。
    "bsk_session_start", "bsk_session_stop", "bsk_navigate", "bsk_click", "bsk_fill",
    # v0.40.0：文件进剪贴板（发图片到聊天软件）。
    "clipboard_write_files",
})
# 19 个只读感知/记忆/计划/名册工具；v0.59.0 新增 get_boot_time_report（开机耗时诊断）。
READONLY = frozenset({
    "get_system_status", "maintenance_checkup", "observe_screen", "get_active_window_text",
    "get_top_processes", "get_recent_fault_events", "get_startup_entries",
    "browser_read", "search_files", "read_document", "propose_plan",
    "remember_fact", "remember_project", "list_projects", "clipboard_read",
    "list_start_menu_apps", "scan_temp_cleanup", "agent_scan", "list_agents",
    "bsk_read",  # v0.34.0：只读 BrowserSkill 页面快照
    "get_boot_time_report",  # v0.59.0：开机耗时诊断（只读）
    "get_device_driver_status",  # v0.59.0：设备驱动状态诊断（只读）
    "get_power_plan_report",  # v0.63.0：电源计划只读报告（当前计划/可用计划/睡眠超时）
    "get_service_status",  # v0.64.0：服务状态只读查询（WMI Win32_Service）
    "analyze_blue_screen",  # v0.65.0：蓝屏/转储只读报告（转储清单 + BugCheck 事件）
    "view_hosts",  # v0.67.0：hosts 文件只读查看（映射清单 + 指纹）
})


def _tool_names(specs):
    return {item["function"]["name"] for item in specs}


class BrainSubsetTests(unittest.TestCase):
    """capabilities 子集助手：收回集合已清空、全集可见。"""

    def test_disabled_set_is_empty(self):
        self.assertEqual(len(capabilities._BRAIN_DISABLED_ACTIONS), 0)

    def test_brain_action_names_is_full_registry(self):
        self.assertEqual(capabilities.brain_action_names(), capabilities.action_names())
        # v0.61.0 加入 search_chat_conversation（搜索并打开会话）：50 → 51；
        # v0.62.0 加入 click_text_in_window（看图点字一步式）：51 → 52；
        # v0.63.0 加入 set_power_plan（切换电源计划）：52 → 53；
        # v0.64.0 加入 restart_service（重启白名单服务）：53 → 54；
        # v0.66.0 加入 dism_scan（DISM 组件存储只读扫描）：54 → 55；
        # v0.67.0 加入 edit_hosts（编辑 hosts 文件）：55 → 56；
        # v0.69.0 加入 empty_recycle_bin（清空回收站）：56 → 57；
        # v0.73.0 加入 send_mail（QQ 邮箱发信）：57 → 58；
        # v0.74.0 加入 create_calendar_event（QQ 邮箱日历新建日程）：58 → 59；
        # v0.75.0 加入 delete_calendar_event（QQ 邮箱日历删除日程）：59 → 60
        # v0.79.0 加入 set_volume（精确音量百分比，亲手干活）：60 → 61
        # v0.82.0 加入 4 个键鼠原语（亲手干活）：61 → 65
        # v0.84.0 加入 4 个新建文档动作（亲手干活）：65 → 69
        self.assertEqual(len(capabilities.brain_action_names()), 69)

    def test_brain_action_names_equals_registry_minus_empty(self):
        self.assertEqual(
            capabilities.brain_action_names(),
            capabilities.action_names() - capabilities._BRAIN_DISABLED_ACTIONS,
        )

    def test_unlocked_plus_always_on_partition_registry(self):
        # 27 解封 + 20 常驻（含 v0.40.0 的 clipboard_write_files、v0.50.0 的 find_text_on_screen）
        # + v0.51.0 的 open_chat_conversation（解封）= 48；v0.59.0 常驻新增 sfc_scan、
        # firewall_rule_lookup（系统文件只读校验 + 防火墙规则查询）= 注册表 50；
        # v0.61.0 解封新增 search_chat_conversation（搜索并打开会话）= 51；
        # v0.62.0 解封新增 click_text_in_window（看图点字一步式）= 52；
        # v0.63.0 常驻新增 set_power_plan（切换电源计划）= 53；
        # v0.64.0 常驻新增 restart_service（重启白名单服务）= 54；
        # v0.66.0 常驻新增 dism_scan（DISM 组件存储只读扫描）= 55；
        # v0.67.0 常驻新增 edit_hosts（编辑 hosts 文件）= 56；
        # v0.69.0 常驻新增 empty_recycle_bin（清空回收站）= 57；
        # v0.73.0 常驻新增 send_mail（QQ 邮箱发信）= 58；
        # v0.74.0 常驻新增 create_calendar_event（QQ 邮箱日历新建日程）= 59，
        # v0.75.0 常驻新增 delete_calendar_event（QQ 邮箱日历删除日程）= 60，
        # v0.79.0 加入 set_volume（精确音量百分比）= 61，无交集、无遗漏。
        # v0.82.0 加入 4 个键鼠原语 = 65，无交集、无遗漏。
        # v0.84.0 加入 4 个新建文档动作 = 69，无交集、无遗漏。
        self.assertEqual(len(capabilities.action_names()), 69)
        self.assertFalse(UNLOCKED & ALWAYS_ON)
        self.assertEqual(UNLOCKED | ALWAYS_ON, capabilities.action_names())

    def test_is_brain_disabled_always_false(self):
        for name in UNLOCKED | ALWAYS_ON:
            self.assertFalse(capabilities.is_brain_disabled(name), name)
        self.assertFalse(capabilities.is_brain_disabled("不存在的工具"))

    def test_brain_tool_specs_is_full_and_ordered(self):
        specs = capabilities.brain_tool_specs()
        names = _tool_names(specs)
        self.assertEqual(names, capabilities.action_names())
        full_order = [s["function"]["name"] for s in capabilities.tool_specs()]
        self.assertEqual([s["function"]["name"] for s in specs], full_order)

    def test_engines_retained_for_unlocked_tools(self):
        # 解封工具仍在注册表、引擎 validate/execute 可调用。
        for name in UNLOCKED:
            self.assertIn(name, capabilities.action_names())
            cap = capabilities.registry().get(name)
            self.assertTrue(callable(cap.validate), name)
            self.assertTrue(callable(cap.execute), name)

    def test_delegate_gui_internal_engines_retained(self):
        # delegate_gui 直调 open_app / ui_fill 引擎；解封后两者也在大脑工具面。
        self.assertIn("delegate_gui", capabilities.brain_action_names())
        for engine_name in ("open_app", "ui_fill"):
            self.assertIn(engine_name, capabilities.action_names())
            self.assertFalse(capabilities.is_brain_disabled(engine_name))
            self.assertTrue(callable(capabilities.registry().get(engine_name).execute))


class BrainToolSurfaceTests(unittest.TestCase):
    """ai_client 大脑工具面：TOOLS / propose_plan enum 全开。"""

    def test_tools_includes_all_unlocked(self):
        names = _tool_names(ai_client.TOOLS)
        self.assertTrue(UNLOCKED.issubset(names), "27 项解封能力必须全部出现在 TOOLS")

    def test_tools_includes_always_on_and_readonly(self):
        names = _tool_names(ai_client.TOOLS)
        self.assertTrue(ALWAYS_ON.issubset(names))
        self.assertTrue(READONLY.issubset(names))

    def test_tools_count_is_70(self):
        # 51 动作 + 25 只读 = 76（v0.40.0 加入 clipboard_write_files 文件进剪贴板，
        # v0.50.0 加入 find_text_on_screen 画面文字定位，v0.51.0 加入 open_chat_conversation，
        # v0.54.0 加入 network_diagnose 网络诊断只读工具，v0.58.0 加入 app_profile 软件档案，
        # v0.59.0 加入 sfc_scan + firewall_rule_lookup 两个系统维护动作 + get_boot_time_report、
        # get_device_driver_status 两个只读诊断工具，v0.61.0 加入 search_chat_conversation
        # 搜索并打开会话动作，v0.62.0 加入 click_text_in_window 看图点字一步式动作，
        # v0.63.0 加入 set_power_plan 提权动作 + get_power_plan_report 只读诊断工具，
        # v0.64.0 加入 restart_service 提权动作 + get_service_status 只读诊断工具，
        # v0.65.0 加入 analyze_blue_screen 只读诊断工具（纯只读，无新动作），
        # v0.66.0 加入 dism_scan 提权动作（无新只读工具），
        # v0.67.0 加入 edit_hosts 提权动作 + view_hosts 只读诊断工具，
        # v0.69.0 加入 empty_recycle_bin 提权动作（无新只读工具），
        # v0.70.0 加入 recall_fact 只读查询工具（无新动作），
        # v0.73.0 加入 send_mail 动作 + list_mails/read_mail 两个只读工具（QQ 邮箱）；
        # v0.74.0 加入 create_calendar_event 动作 + list_calendars/list_calendar_events
        # 两个只读工具（QQ 邮箱日历，CalDAV）；
        # v0.75.0 加入 delete_calendar_event 动作（QQ 邮箱日历删除日程，无新只读工具）。
        # v0.79.0 加入 set_volume 动作（精确音量百分比，无新只读工具）。
        # v0.80.0 加入 web_search/fetch_page 两个只读工具（联网检索与正文抓取）。
        # v0.81.0 加入 search_content 只读工具（文档正文全文检索）。
        # v0.82.0 加入 list_windows 只读工具 + 4 个键鼠原语动作。
        # v0.84.0 加入 4 个新建文档动作（无新只读工具）→ 69 动作 + 38 只读 = 107。
        # v1.0.7 加入 confirm_fact 只读性写工具（把候选记忆升级为已确认，
        # 无新只读诊断工具）→ 69 动作 + 39 只读 = 108。
        # v1.0.26 加入 resolve_name 只读工具（转写错字时按读音找本机名字，
        # 无新动作）→ 69 动作 + 40 只读 = 109。
        # v1.0.30 加入 recent_activity 只读工具（本机活动时间线）→ 69 + 41 = 110。
        # 方法名保留旧名，避免变异脚本按名定位失效。
        self.assertEqual(len(ai_client.TOOLS), 110)
        self.assertEqual(len(_tool_names(ai_client.TOOLS)), 110)

    def test_propose_plan_enum_is_full_actions(self):
        spec = next(
            item for item in ai_client.TOOLS
            if item["function"]["name"] == "propose_plan"
        )
        enum = spec["function"]["parameters"]["properties"]["steps"]["items"]["properties"]["tool"]["enum"]
        self.assertEqual(enum, sorted(capabilities.action_names()))
        self.assertTrue(UNLOCKED.issubset(set(enum)))

    def test_side_effect_tools_still_full_safety_net(self):
        # 有副作用重试安全网保持全集：解封动作也标副作用，失败绝不自动重放。
        self.assertTrue(UNLOCKED.issubset(ai_client.SIDE_EFFECT_TOOLS))
        self.assertIn("remember_fact", ai_client.SIDE_EFFECT_TOOLS)
        self.assertIn("remember_project", ai_client.SIDE_EFFECT_TOOLS)

    def test_high_risk_gate_independent_of_unlock(self):
        # 解封不放宽高危闸门：删文件/结束进程仍由独立清单判定为高危。
        high = set(capabilities.high_risk_names())
        self.assertIn("delete_path", high)
        self.assertIn("end_process", high)
        self.assertTrue(capabilities.is_high_risk("delete_path"))

    def test_readonly_sensing_all_present(self):
        names = _tool_names(ai_client.TOOLS)
        for name in READONLY:
            self.assertIn(name, names)


class PureBrainPromptTests(unittest.TestCase):
    """SYSTEM_PROMPT 系统级 AI 定位重写到位（不再是纯大脑）。"""

    def test_system_level_ai_positioning(self):
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("系统级 AI 定位（v0.33.0）", p)
        self.assertIn("大脑兼手脚，能直接控制电脑上的一切", p)
        self.assertNotIn("纯大脑定位（v0.27.0）", p)
        self.assertNotIn("已从你这里收回，一律派给合适的 Agent 去做，绝不亲自动手", p)

    def test_help_user_think_through_work(self):
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("帮他想清楚", p)
        self.assertIn("拆解任务", p)

    def test_no_more_retracted_guidance(self):
        p = ai_client.SYSTEM_PROMPT
        self.assertNotIn("打开网站、导航、点击、填表这类手脚活已收回", p)
        self.assertNotIn("写剪贴板已收回", p)
        self.assertNotIn("打开本地文件这类手脚活已收回", p)
        self.assertNotIn("这类手脚动作已收回", p)
        self.assertNotIn("打开应用这类手脚活已收回", p)
        self.assertNotIn("亲自干活的手脚工具已收回", p)

    def test_dispatch_and_hands_on_retained(self):
        p = ai_client.SYSTEM_PROMPT
        for token in ("delegate_cli", "delegate_gui", "delegate_stop",
                      "clean_temp_files", "end_process", "network_repair",
                      "observe_screen", "read_ui_tree", "search_files",
                      "open_app", "ui_click", "mouse_click", "create_text_file"):
            self.assertIn(token, p)

    def test_safety_gates_not_relaxed(self):
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("安全闸门一条都不放宽", p)
        self.assertIn("绝不替用户点", p)
        self.assertIn("嘴炮铁律", p)
        self.assertIn("高危动作", p)


class BrainDisabledGuardTests(unittest.TestCase):
    """v0.33.0：v0.27.1 硬拒守卫随收回集合清空而失效——解封动作正常走执行确认。

    双向判据（改坏必红）：
      A 幻觉直调解封动作 → 正常触发 action_requested（不再 status=brain_disabled）；
      B propose_plan 含解封步骤 → 正常进入预览批准（不再被拒）；
      C 执行被用户拒绝 → 如实回报（确认闸门仍生效、不自动执行）；
      D 引擎/注册表完整保留，delegate_gui 内部直调不受影响。
    """

    def _worker(self):
        return ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": 4, "max_actions_per_step": 2}},
            [{"role": "user", "content": "测试"}],
        )

    @staticmethod
    def _tool_call(name, arguments=None, call_id="c1"):
        return {"id": call_id, "type": "function",
                "function": {"name": name,
                             "arguments": json.dumps(arguments or {}, ensure_ascii=False)}}

    @patch("app.ai_client.call_api")
    def test_unlocked_action_goes_to_confirmation(self, mock_api):
        mock_api.side_effect = [
            {"role": "assistant", "content": "",
             "tool_calls": [self._tool_call("open_app", {"app": "notepad"})]},
            {"role": "assistant", "content": "好的，已打开"},
        ]
        worker = self._worker()
        fired = []
        worker.action_requested.connect(
            lambda rid, name, args: (fired.append(name),
                                     worker.resolve_action(rid, True, "x", status="completed")))
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()

        self.assertEqual(fired, ["open_app"], "解封动作必须正常触发执行确认")
        self.assertEqual(ok, ["好的，已打开"], errors)
        tool_messages = [m for m in mock_api.call_args_list[1].args[1]
                         if m.get("role") == "tool"]
        payload = json.loads(tool_messages[0]["content"])
        self.assertNotEqual(payload.get("status"), "brain_disabled")

    @patch("app.ai_client.call_api")
    def test_all_unlocked_actions_reach_confirmation(self, mock_api):
        for name, args in (("open_website", {"url": "https://example.com"}),
                           ("type_text", {"text": "x"}),
                           ("ui_click", {"title": "记事本", "locator": {"name": "保存"}}),
                           ("create_text_file", {"path": "C:/x/a.txt", "content": "hi"})):
            with self.subTest(name=name):
                mock_api.reset_mock()
                mock_api.side_effect = [
                    {"role": "assistant", "content": "",
                     "tool_calls": [self._tool_call(name, args)]},
                    {"role": "assistant", "content": "已完成"},
                ]
                worker = self._worker()
                fired = []
                worker.action_requested.connect(
                    lambda rid, name, args: (fired.append(name),
                                             worker.resolve_action(rid, True, "x", status="completed")))
                worker.run()
                self.assertEqual(fired, [name], name)
                payload = json.loads(
                    [m for m in mock_api.call_args_list[1].args[1]
                     if m.get("role") == "tool"][0]["content"])
                self.assertNotEqual(payload.get("status"), "brain_disabled", name)

    @patch("app.ai_client.call_api")
    def test_unlocked_step_in_plan_accepted(self, mock_api):
        mock_api.side_effect = [
            {"role": "assistant", "content": "", "tool_calls": [self._tool_call(
                "propose_plan", {"title": "干活计划", "steps": [
                    {"tool": "open_app", "arguments": {"app": "notepad"}}]})]},
            # 批准后模型再发一轮：执行计划里的解封步骤。
            {"role": "assistant", "content": "", "tool_calls": [
                self._tool_call("open_app", {"app": "notepad"})]},
            {"role": "assistant", "content": "计划已批准执行"},
        ]
        worker = self._worker()
        plan_fired, actions_fired = [], []
        worker.plan_requested.connect(
            lambda rid, plan: (plan_fired.append(plan),
                               worker.resolve_plan(rid, True, "批准")))
        worker.action_requested.connect(
            lambda rid, name, args: (actions_fired.append(name),
                                     worker.resolve_action(rid, True, "x", status="completed")))
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()

        # 双向判据：含解封步骤的计划不再被守卫拒绝（进入批准预览），
        # 且批准后步骤正常走到执行确认（status != brain_disabled）。
        self.assertEqual(len(plan_fired), 1, "含解封步骤的计划应正常进入批准预览")
        self.assertEqual(actions_fired, ["open_app"], "批准后的解封步骤应正常执行")
        self.assertEqual(ok, ["计划已批准执行"], errors)

    @patch("app.ai_client.call_api")
    def test_confirmation_denial_is_honest(self, mock_api):
        # 确认闸门仍生效：用户拒绝动作时不冒充成功。
        mock_api.side_effect = [
            {"role": "assistant", "content": "",
             "tool_calls": [self._tool_call("delete_path", {"path": "C:/x/a.txt"})]},
            {"role": "assistant", "content": "好的，已取消删除"},
        ]
        worker = self._worker()
        fired = []
        worker.action_requested.connect(
            lambda rid, name, args: (fired.append(name),
                                     worker.resolve_action(rid, False, "用户取消", status="cancelled")))
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()

        self.assertEqual(fired, ["delete_path"], "高危动作仍触发逐项确认")
        self.assertEqual(ok, ["好的，已取消删除"], errors)

    def test_guard_does_not_touch_engine_registry(self):
        # 引擎与注册表完整保留，delegate_gui 内部直调 open_app/ui_fill 不受影响。
        for engine_name in ("open_app", "ui_fill", "type_text", "open_website"):
            self.assertFalse(capabilities.is_brain_disabled(engine_name))
            self.assertIn(engine_name, capabilities.action_names())
            self.assertTrue(callable(capabilities.registry().get(engine_name).execute))


if __name__ == "__main__":
    unittest.main()
