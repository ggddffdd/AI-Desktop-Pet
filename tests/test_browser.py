import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import actions, ai_client, browser, capabilities


class BrowserValidationTests(unittest.TestCase):
    def test_validate_navigation_accepts_standard_https(self):
        label, value = browser.validate(
            "browser_navigate", {"url": "https://example.com/a?b=1"}
        )
        self.assertIn("Edge", label)
        self.assertEqual(value, "https://example.com/a?b=1")

    def test_validate_rejects_non_http_and_embedded_credentials(self):
        for url in (
            "file:///C:/Windows/win.ini",
            "javascript:alert(1)",
            "https://user:pass@example.com/",
        ):
            with self.assertRaises(ValueError):
                browser.validate("browser_navigate", {"url": url})

    def test_click_accepts_selector_or_text_and_rejects_bad_type(self):
        _label, value = browser.validate(
            "browser_click", {"target": "#login", "target_type": "selector"}
        )
        self.assertEqual(value, {"target": "#login", "target_type": "selector"})
        _label, value = browser.validate(
            "browser_click", {"target": "登录", "target_type": "text"}
        )
        self.assertEqual(value["target_type"], "text")
        with self.assertRaises(ValueError):
            browser.validate(
                "browser_click", {"target": "登录", "target_type": "script"}
            )
        with self.assertRaises(ValueError):
            browser.validate("browser_click", {"target": "a\nb", "target_type": "text"})

    def test_fill_requires_bounded_text_and_selector(self):
        label, value = browser.validate(
            "browser_fill", {"selector": "#q", "text": "hello"}
        )
        self.assertIn("#q", label)
        self.assertEqual(value, {"selector": "#q", "text": "hello"})
        with self.assertRaises(ValueError):
            browser.validate("browser_fill", {"selector": "", "text": "hello"})
        with self.assertRaises(ValueError):
            browser.validate("browser_fill", {"selector": "#q", "text": "x" * 2001})

    def test_revalidate_click_binds_current_page_url(self):
        with patch(
            "app.browser.current_page_url",
            return_value="https://docs.example.com/page",
        ):
            _label, value = browser.revalidate(
                "browser_click", {"target": "#go", "target_type": "selector"}
            )
        self.assertEqual(value["url"], "https://docs.example.com/page")

    def test_read_does_not_launch_a_browser(self):
        with patch("app.browser._version", return_value=None), patch(
            "app.browser.ensure_browser"
        ) as ensure:
            with self.assertRaises(browser.BrowserError):
                browser.read_page()
        ensure.assert_not_called()

    def test_click_does_not_launch_a_browser(self):
        with patch("app.browser._version", return_value=None), patch(
            "app.browser.ensure_browser"
        ) as ensure:
            with self.assertRaises(browser.BrowserError):
                browser.click("#go")
        ensure.assert_not_called()


class BrowserCapabilityTests(unittest.TestCase):
    def test_browser_actions_are_registered_high_risk_and_not_undoable(self):
        for name in ("browser_navigate", "browser_click", "browser_fill"):
            self.assertIn(name, capabilities.action_names())
            self.assertIn(name, actions.ACTION_NAMES)
            self.assertTrue(capabilities.is_high_risk(name))
            self.assertFalse(capabilities.has_undo(name))
        self.assertIn("browser_read", {
            item["function"]["name"] for item in ai_client.TOOLS
        })

    def test_browser_permission_toggle_denies_all_side_effect_browser_actions(self):
        policy = capabilities.policy_from_config(
            {"permissions": {"allow_browser": False}}
        )
        with self.assertRaises(capabilities.PermissionDenied):
            capabilities.validate(
                "browser_navigate", {"url": "https://example.com"}, policy=policy
            )
        with self.assertRaises(capabilities.PermissionDenied):
            capabilities.validate(
                "browser_click", {"target": "#go", "target_type": "selector"},
                policy=policy,
            )

    def test_browser_actions_follow_web_domain_allowlist(self):
        policy = capabilities.policy_from_config({
            "permissions": {
                "allow_browser": True,
                "web_domains": ["example.com"],
            }
        })
        capabilities.validate(
            "browser_navigate", {"url": "https://docs.example.com/a"}, policy=policy
        )
        with self.assertRaises(capabilities.PermissionDenied):
            capabilities.validate(
                "browser_navigate", {"url": "https://other.example/a"}, policy=policy
            )
        with patch(
            "app.browser.current_page_url",
            return_value="https://other.example/page",
        ):
            with self.assertRaises(capabilities.PermissionDenied):
                capabilities.revalidate(
                    "browser_click",
                    {"target": "#go", "target_type": "selector"},
                    policy=policy,
                )

    def test_readonly_browser_tool_uses_browser_reader(self):
        with patch("app.browser.read_page", return_value={"title": "Example"}) as read, patch(
            "app.config.load", return_value={"permissions": {"allow_browser": True}}
        ):
            result = ai_client.run_readonly_tool("browser_read", {"max_chars": 2000})
        self.assertEqual(result["title"], "Example")
        read.assert_called_once_with(2000)

    def test_readonly_browser_tool_respects_permission_toggle(self):
        with patch("app.browser.read_page") as read, patch(
            "app.config.load", return_value={"permissions": {"allow_browser": False}}
        ):
            with self.assertRaises(ValueError):
                ai_client.run_readonly_tool("browser_read", {})
        read.assert_not_called()


if __name__ == "__main__":
    unittest.main()
