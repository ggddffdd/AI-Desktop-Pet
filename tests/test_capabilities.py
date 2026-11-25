import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import actions, ai_client, capabilities


class CapabilityRegistryTests(unittest.TestCase):
    def test_every_action_has_one_generated_tool_spec(self):
        registry = capabilities.registry()
        names = set(registry.names())
        self.assertEqual(names, set(actions.ACTION_NAMES))
        tool_names = [item["function"]["name"] for item in registry.tool_specs()]
        self.assertEqual(len(tool_names), len(set(tool_names)))
        self.assertEqual(set(tool_names), names)
        self.assertEqual(len(ai_client.TOOLS), len({
            item["function"]["name"] for item in ai_client.TOOLS
        }))
        self.assertIn("browser_read", {
            item["function"]["name"] for item in ai_client.TOOLS
        })

    def test_delegate_default_on_and_metadata(self):
        # v0.21.1 按大哥指示「点名就派」：默认开启，但仍逐项确认（high risk）。
        policy = capabilities.policy_from_config({})
        policy.check_toggle("delegate_cli")
        policy.check_toggle("delegate_stop")
        self.assertTrue(capabilities.is_high_risk("delegate_cli"))
        self.assertFalse(capabilities.is_high_risk("delegate_stop"))
        self.assertFalse(capabilities.has_undo("delegate_cli"))

    def test_delegate_toggle_off_denies_both_delegate_tools(self):
        policy = capabilities.policy_from_config({
            "permissions": {"allow_delegate_cli": False}
        })
        for name in ("delegate_cli", "delegate_stop"):
            with self.assertRaises(capabilities.PermissionDenied):
                policy.check_toggle(name)

    def test_delegate_cli_toggle_opens_but_client_still_gates(self):
        from app import delegate_cli
        policy = capabilities.policy_from_config({
            "permissions": {"allow_delegate_cli": True}
        })
        policy.check_toggle("delegate_cli")  # 开关通过
        delegate_cli.configure(None)
        with self.assertRaises(delegate_cli.DelegateError):
            capabilities.validate(
                "delegate_cli", {"agent": "dsh", "task": "做点事"}, policy=policy
            )

    def test_risk_and_undo_metadata_are_centralized(self):
        self.assertTrue(capabilities.is_high_risk("create_text_file"))
        self.assertTrue(capabilities.is_high_risk("browser_click"))
        self.assertFalse(capabilities.is_high_risk("open_website"))
        self.assertTrue(capabilities.has_undo("create_text_file"))
        self.assertFalse(capabilities.has_undo("open_file"))
        self.assertIn(
            "file:write", capabilities.scope_label("create_text_file", {"path": "x"})
        )

    def test_web_and_app_scope_policy_is_enforced(self):
        policy = capabilities.policy_from_config({
            "permissions": {
                "apps": ["notepad"],
                "web_domains": ["example.com"],
            }
        })
        capabilities.validate(
            "open_website", {"url": "https://docs.example.com/a"}, policy=policy
        )
        with self.assertRaises(ValueError):
            capabilities.validate(
                "open_website", {"url": "https://example.org/a"}, policy=policy
            )
        capabilities.validate("open_app", {"app": "notepad"}, policy=policy)
        with self.assertRaises(ValueError):
            capabilities.validate("open_app", {"app": "calculator"}, policy=policy)

    def test_browser_toggle_is_enforced(self):
        policy = capabilities.policy_from_config({
            "permissions": {"allow_browser": False}
        })
        with self.assertRaises(capabilities.PermissionDenied):
            capabilities.validate(
                "browser_navigate", {"url": "https://example.com"}, policy=policy
            )

    def test_new_capability_can_be_registered_without_main_changes(self):
        cap = capabilities.Capability(
            name="test_echo",
            risk="normal",
            scope_kind="test",
            tool=capabilities._tool("test_echo", "test only"),
            validate=lambda name, arguments: ("测试回显", str(arguments.get("text", ""))),
            revalidate=lambda name, value: ("测试回显", str(value)),
            execute=lambda name, value: "已回显：" + value,
            verify=lambda name, value: (True, "验证通过"),
        )
        registry = capabilities.CapabilityRegistry([cap])
        label, value = registry.validate("test_echo", {"text": "hi"})
        self.assertEqual(label, "测试回显")
        self.assertEqual(value, "hi")
        self.assertEqual(registry.execute("test_echo", value), "已回显：hi")
        self.assertEqual(registry.tool_specs()[0]["function"]["name"], "test_echo")

    def test_duplicate_capability_is_rejected(self):
        cap = capabilities.Capability(
            name="duplicate_test",
            risk="normal",
            scope_kind="test",
            tool=capabilities._tool("duplicate_test", "test"),
        )
        registry = capabilities.CapabilityRegistry([cap])
        with self.assertRaises(ValueError):
            registry.register(cap)


if __name__ == "__main__":
    unittest.main()
