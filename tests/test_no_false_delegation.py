"""v0.37.0：用户说「用某软件做某操作」不能误判成 GUI 派单。

实录驱动：大哥说「用微信给媳妇儿发消息，问她吃了没」，小伴把微信当成 GUI
Agent 走了 delegate_gui，权限没开被拒；另一条「派单被拒不许换工具」的规则
又把它钉死在给手动步骤。这里锁住修复后的判据：
1. 提示词明确区分「亲手操作软件」和「派给 Agent」；
2. 派单被拒时按用户本意分两种处理，不再一刀切停手；
3. 权限报错文案自带「改走亲手工具」的引导。
"""
import unittest

from app import ai_client, capabilities


class PromptDistinctionTests(unittest.TestCase):
    def test_prompt_has_delegation_vs_hands_on_law(self):
        self.assertIn("派单与亲手操作的判别铁律", ai_client.SYSTEM_PROMPT)
        self.assertIn("联系人（媳妇儿、某人）也不是 Agent", ai_client.SYSTEM_PROMPT)
        self.assertIn("把「用某软件干活」当派单是错误路由", ai_client.SYSTEM_PROMPT)

    def test_prompt_rejection_handling_depends_on_user_intent(self):
        self.assertIn("若用户确实点名了某个已登记 Agent", ai_client.SYSTEM_PROMPT)
        self.assertIn("被拒后立刻改用亲手工具", ai_client.SYSTEM_PROMPT)
        self.assertIn("不要停在手动步骤", ai_client.SYSTEM_PROMPT)

    def test_prompt_keeps_named_agent_no_substitute_safety(self):
        # 安全内核不能丢：用户点名 Agent 时仍不许自己顶替。
        self.assertIn("不要自己顶替那个 Agent", ai_client.SYSTEM_PROMPT)


class PermissionMessageTests(unittest.TestCase):
    def _policy(self, **overrides):
        base = {
            "allow_delegate_gui": False,
            "allow_delegate_cli": True,
            "allow_ui_fill": True,
            "ui_mode": "confirmed",
        }
        base.update(overrides)
        return capabilities.policy_from_config({"permissions": base})

    def test_gui_rejection_message_guides_to_hands_on(self):
        pol = self._policy()
        for call in (
            lambda: pol.check_toggle("delegate_gui", {}),
            lambda: pol.check("delegate_gui", {"agent": "微信", "mode": "prompt"}),
        ):
            with self.subTest(call=call):
                with self.assertRaises(capabilities.PermissionDenied) as ctx:
                    call()
                msg = str(ctx.exception)
                self.assertIn("当前权限不允许 GUI 派单", msg)
                self.assertIn("那不是派单", msg)
                self.assertIn("read_ui_tree/ui_click/ui_fill", msg)

    def test_named_agent_delegation_still_blocked_when_switch_off(self):
        # 安全内核：开关关着时，真正点名 Agent 的派单依然被拒。
        pol = self._policy()
        with self.assertRaises(capabilities.PermissionDenied):
            pol.check_toggle("delegate_gui", {"agent": "某登记Agent", "mode": "prompt"})


if __name__ == "__main__":
    unittest.main()
