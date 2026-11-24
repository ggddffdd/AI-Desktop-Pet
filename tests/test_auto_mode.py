"""auto_mode 总开关 + 紧急刹车热键的接线判据（main.py 是脚本，AST 验证接线）。

功能A（auto_mode）：
- ask_confirmation 有 auto_mode 免问分支，条件同时含 policy.auto_mode=="auto"
  与 is_high_risk 二次硬排除，免问路径仍走 run_action_async（revalidate 不放宽）；
- capabilities.PermissionPolicy 有 auto_mode 字段且 policy_from_config 解析；
- config 默认值是保守的 "confirmed"；
- 设置面板三处（构建/load/save）同步；
- 审计快照收录 auto_mode 且 diff 按字符串比较（不按 bool）。

功能B（紧急刹车 Ctrl+Alt+End）：
- hotkey 有 INTERRUPT_HOTKEY_ID 且 parse 支持 "end" 虚拟键；
- pet_window 注册/分发/注销三处接线；
- main 的 confirm_action 与 confirm_plan 开头都有刹车闸门；
- _interrupt_all 幂等（重复按不重复撤销）且回滚走 rollback_plan；
- 发新消息（chat.input.returnPressed）解除刹车。
"""
import ast
import os
import unittest

from app import hotkey


def _main_tree():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "main.py"), "r", encoding="utf-8") as source:
        return ast.parse(source.read())


def _func(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    return None


def _dump(node):
    return ast.dump(node, include_attributes=False)


def _module_source(relpath):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, relpath), "r", encoding="utf-8") as fh:
        return fh.read()


class AutoModePolicyTests(unittest.TestCase):
    def test_policy_has_auto_mode_field_and_parse(self):
        src = _module_source("app/capabilities.py")
        self.assertIn("auto_mode: str = \"confirmed\"", src,
                      "PermissionPolicy 缺少 auto_mode 字段或默认不是保守值")
        self.assertIn('permissions.get("auto_mode", "confirmed")', src,
                      "policy_from_config 未解析 auto_mode")

    def test_config_default_is_confirmed(self):
        src = _module_source("app/config.py")
        self.assertIn('"auto_mode": "confirmed"', src,
                      "config 默认值必须是保守的 confirmed")

    def test_ask_confirmation_has_auto_branch_with_high_risk_guard(self):
        ask = _func(_main_tree(), "ask_confirmation")
        self.assertIsNotNone(ask)
        # 精确定位 auto_mode 那个 If 节点（照抄 trust 测试的精确判据教训：
        # 不能用整个函数 dump，否则其他分支的 is_high_risk 会蒙混过关）。
        auto_branch = None
        for node in ast.walk(ask):
            if isinstance(node, ast.If) and "auto_mode" in _dump(node.test):
                auto_branch = node
                break
        self.assertIsNotNone(auto_branch, "确认链路缺少 auto_mode 免问分支")
        cond = _dump(auto_branch.test)
        self.assertIn("value='auto'", cond, "auto_mode 分支必须精确匹配 \"auto\"（防真值误判）")
        self.assertIn("is_high_risk", cond, "auto_mode 分支缺少高风险二次硬排除")
        body = _dump(auto_branch)
        self.assertIn("run_action_async", body, "免问分支必须仍走执行器（revalidate 不放宽）")

    def test_settings_panel_wires_auto_mode_three_places(self):
        src = _module_source("app/settings_panel.py")
        self.assertIn("self.auto_mode_combo", src, "设置面板缺少 auto_mode 下拉框")
        self.assertIn("auto_mode_combo.findData", src, "设置面板 load 未恢复 auto_mode")
        self.assertIn('"auto_mode": str(self.auto_mode_combo.currentData()',
                      src, "设置面板 save 未写入 auto_mode")

    def test_audit_snapshot_includes_auto_mode_as_string(self):
        from app import permission_audit
        snap = permission_audit.snapshot({"auto_mode": "auto"})
        self.assertEqual(snap["auto_mode"], "auto")
        self.assertEqual(permission_audit.snapshot({})["auto_mode"], "confirmed")
        # diff 必须按字符串比较：confirmed -> auto 出一条变化，不抛 KeyError
        changes = permission_audit.diff({"auto_mode": "confirmed"}, {"auto_mode": "auto"})
        self.assertTrue(any("自动执行档位" in c for c in changes),
                        "diff 未把 auto_mode 变化记入审计")


class InterruptHotkeyTests(unittest.TestCase):
    def test_interrupt_hotkey_id_exists(self):
        self.assertEqual(getattr(hotkey, "INTERRUPT_HOTKEY_ID", None), 3)

    def test_parse_supports_end_key(self):
        mod, vk = hotkey.parse("ctrl+alt+end")
        self.assertEqual(vk, 0x23, "parse 不认识 end 键")
        self.assertNotEqual(mod, 0)

    def test_pet_window_registers_dispatches_unregisters(self):
        src = _module_source("app/pet_window.py")
        self.assertIn("interrupt_hotkey_pressed = Signal()", src, "缺少刹车 Signal")
        self.assertIn("hotkey.INTERRUPT_HOTKEY_ID", src)
        self.assertIn('"ctrl+alt+end"', src, "未注册 Ctrl+Alt+End")
        self.assertIn("self.interrupt_hotkey_pressed.emit()", src,
                      "nativeEvent 未分发刹车热键")
        self.assertIn("hotkey.unregister(self.winId(), hotkey.INTERRUPT_HOTKEY_ID)",
                      src, "closeEvent 未注销刹车热键")

    def test_main_wires_interrupt_signal(self):
        src = _module_source("main.py")
        self.assertIn("pet.interrupt_hotkey_pressed.connect(_interrupt_all)",
                      src, "main 未把刹车热键接到 _interrupt_all")

    def test_confirm_action_has_interrupt_gate(self):
        ask = _func(_main_tree(), "ask_confirmation")
        self.assertIsNotNone(ask)
        dump = _dump(ask)
        self.assertIn("interrupt_stop", dump, "确认链路缺少刹车闸门")
        self.assertIn("'is_set'", dump.replace('"is_set"', "'is_set'"), "闸门未检查刹车标志")
        self.assertIn("interrupt_halt", dump, "刹车拦截缺少审计记录")
        self.assertIn("resolve_action", dump, "刹车拦截必须 resolve 请求（不能悬死）")

    def test_confirm_plan_has_interrupt_gate(self):
        plan = _func(_main_tree(), "confirm_plan")
        self.assertIsNotNone(plan)
        dump = _dump(plan)
        self.assertIn("interrupt_stop", dump, "计划链路缺少刹车闸门")
        self.assertIn("resolve_plan", dump, "刹车拦截必须 resolve 请求（不能悬死）")

    def test_interrupt_all_is_idempotent_and_rolls_back(self):
        handler = _func(_main_tree(), "_interrupt_all")
        self.assertIsNotNone(handler, "缺少 _interrupt_all 处理函数")
        dump = _dump(handler)
        self.assertIn("was_active", dump, "缺少幂等保护：重复按会重复撤销")
        self.assertIn("'rollback_plan'", dump, "回滚必须复用 RollbackBatch 逆序计划")
        self.assertIn("'clear'", dump, "回滚后未清空撤销栈")

    def test_new_message_resumes(self):
        src = _module_source("main.py")
        self.assertIn("chat.input.returnPressed.connect(_resume_after_interrupt)",
                      src, "发新消息未接解除刹车钩子")
        self.assertIn("interrupt_stop.clear()", src, "解除钩子未清刹车标志")


if __name__ == "__main__":
    unittest.main()
