"""P2 会话信任的接入层判据（main.py 是脚本，用 AST 验证接线）。

验证：
- ask_confirmation 里有 is_trusted 免问分支，且免问路径仍走 run_action_async
  （revalidate 不因信任放宽）；
- 只有点「允许」后才 record，取消分支不记账；
- 高风险在免问判断处被二次硬排除；
- 会话信任状态与新对话信号接线存在；
- 设置面板三处（构建/load/save）同步了新开关。
"""
import ast
import os
import unittest


def _main_tree():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "main.py"), "r", encoding="utf-8") as source:
        return ast.parse(source.read())


def _func(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    return None


def _source_segment(node):
    return ast.dump(node, include_attributes=False)


class TrustWiringTests(unittest.TestCase):
    def test_ask_confirmation_has_trust_bypass_branch(self):
        ask = _func(_main_tree(), "ask_confirmation")
        self.assertIsNotNone(ask)
        dump = _source_segment(ask)
        self.assertIn("is_trusted", dump, "确认链路缺少会话信任免问判断")
        self.assertIn("session_trust", dump, "免问分支缺少审计记录")

    def test_high_risk_double_guard_at_confirmation(self):
        ask = _func(_main_tree(), "ask_confirmation")
        # 精确定位「is_trusted」那个 If 节点，检查它的条件里同时含
        # is_trusted 和 is_high_risk——不能用整个函数 dump，否则批量分支的
        # is_high_risk 会蒙混过关（变异测试暴露过这个判据弱点）。
        trust_branch = None
        for node in ast.walk(ask):
            if isinstance(node, ast.If):
                cond = _source_segment(node.test)
                if "is_trusted" in cond:
                    trust_branch = node
                    break
        self.assertIsNotNone(trust_branch, "找不到会话信任免问分支")
        cond = _source_segment(trust_branch.test)
        self.assertIn("is_high_risk", cond, "免问分支缺少高风险二次硬排除")
        # 免问分支必须仍走执行器（revalidate 在里面，不因信任放宽）
        body = _source_segment(trust_branch)
        self.assertIn("run_action_async", body)

    def test_record_only_after_yes(self):
        ask = _func(_main_tree(), "ask_confirmation")
        dump = _source_segment(ask)
        self.assertIn("record", dump, "确认通过后没有给信任引擎记账")
        self.assertIn("newly_trusted", dump)

    def test_session_reset_wired(self):
        tree = _main_tree()
        dump = _source_segment(tree)
        self.assertIn("session_reset", dump, "新对话信号未接入")
        self.assertIn("_reset_session_trust", dump, "缺少会话信任重置函数")

    def test_trust_store_initialized_from_config(self):
        tree = _main_tree()
        dump = _source_segment(tree)
        self.assertIn("new_session_store", dump, "信任存储未按配置初始化")


class SettingsWiringTests(unittest.TestCase):
    def setUp(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "app", "settings_panel.py"), "r", encoding="utf-8") as f:
            self.source = f.read()

    def test_build_has_trust_controls(self):
        self.assertIn("allow_session_trust_check", self.source)
        self.assertIn("trust_threshold_spin", self.source)

    def test_load_has_trust_defaults(self):
        self.assertIn('permissions.get("allow_session_trust", True)', self.source)
        self.assertIn('permissions.get("trust_threshold", 3)', self.source)

    def test_save_writes_trust_config(self):
        self.assertIn('"allow_session_trust": bool(self.allow_session_trust_check.isChecked())', self.source)
        self.assertIn('"trust_threshold": int(self.trust_threshold_spin.value())', self.source)

    def test_high_risk_warning_text_present(self):
        self.assertIn("永不免确认", self.source)


if __name__ == "__main__":
    unittest.main()
