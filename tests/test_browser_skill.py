"""BrowserSkill bridge tests — argument validation, CLI contract, safety gates.

Real CLI calls are avoided here (covered by tools/e2e_browser_skill.py); the
mock targets the exact argv shape so a wrong flag order or a shell=True
regression turns these tests red.
"""
import json
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import browser_skill as bs, capabilities, config


class _Completed:
    def __init__(self, code=0, out="{}", err=""):
        self.returncode = code
        self.stdout = out.encode() if isinstance(out, str) else out
        self.stderr = err.encode() if isinstance(err, str) else err


class ValidationTests(unittest.TestCase):
    def test_url_only_http_https(self):
        for good in ("https://example.com", "http://localhost:8080/a?b=1"):
            self.assertEqual(bs._validate_url(good), good)
        for bad in ("", "file:///C:/x", "javascript:alert(1)", "ftp://x", "not a url", 42):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                bs._validate_url(bad)

    def test_target_ref_or_simple_selector(self):
        self.assertEqual(bs._validate_target("@e3"), "@e3")
        self.assertEqual(bs._validate_target("#login"), "#login")
        for bad in ("", "a" * 400, "button; rm -rf", "div | cmd", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                bs._validate_target(bad)

    def test_text_refuses_secrets_and_nul(self):
        self.assertEqual(bs._validate_text("hello"), "hello")
        for bad in ("", "a" * 5000, "my password is x", "验证码 1234", "支付 100", "a\x00b"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                bs._validate_text(bad)

    def test_session_strict(self):
        self.assertEqual(bs._validate_session("abc-123"), "abc-123")
        for bad in ("", "abc;rm", "../../x", 42, "a" * 100):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                bs._validate_session(bad)

    def test_validate_binds_session_to_every_write(self):
        cases = {
            "bsk_navigate": {"url": "https://example.com", "session": "s1"},
            "bsk_click": {"target": "@e1", "session": "s1"},
            "bsk_fill": {"target": "@e2", "text": "hello", "session": "s1"},
            "bsk_session_stop": {"session": "s1"},
        }
        for name, args in cases.items():
            with self.subTest(name=name):
                label, value = bs.validate(name, args)
                self.assertTrue(label)
                self.assertEqual(value["session"], "s1")
                self.assertEqual(bs.revalidate(name, value)[1], value)
                missing = dict(args)
                missing.pop("session")
                with self.assertRaises(ValueError):
                    bs.validate(name, missing)

    def test_fill_confirmation_shows_preview_and_truncates(self):
        # 用户必须看到填写内容才能判断该不该确认；敏感词在 _validate_text
        # 已被拒绝，所以预览不会泄露密码/验证码。长文本只显示前 60 字。
        label, value = bs.validate("bsk_fill", {
            "target": "@e5", "text": "普通内容", "session": "s1",
        })
        self.assertIn("@e5", label)
        self.assertIn("普通内容", label)
        long_label, _ = bs.validate("bsk_fill", {
            "target": "@e5", "text": "x" * 300, "session": "s1",
        })
        self.assertIn("…", long_label)
        self.assertLessEqual(len(long_label), 120)


class CliContractTests(unittest.TestCase):
    def test_json_flag_precedes_subcommand(self):
        """--json after the subcommand silently returns plain text on a live daemon."""
        captured = []

        def fake_run(args, timeout=None):
            captured.append(args)
            return (0, '{"ok": true}', "")

        with patch.object(bs, "_run", side_effect=fake_run):
            payload = bs._call(["session", "stop", "s1"])
        self.assertEqual(payload, {"ok": True})
        self.assertEqual(captured[0][:2], ["--json", "session"])

    def test_no_shell_and_no_auto_daemon(self):
        with patch.object(bs.subprocess, "run", return_value=_Completed()) as run:
            bs._run(["--json", "status"])
        kwargs = run.call_args.kwargs
        self.assertEqual(kwargs["shell"], False)
        self.assertEqual(kwargs["env"]["BSK_AUTO_START"], "0")
        self.assertIsInstance(run.call_args.args[0], list)

    def test_daemon_not_detached(self):
        """Daemon must be a normal child: detached start is blocked by Job Objects."""
        with patch.object(bs, "daemon_status", side_effect=[None, None, None, {"ok": True}]), \
             patch.object(bs, "_daemon_file_alive", return_value=False), \
             patch.object(bs.subprocess, "Popen", return_value=object()) as popen:
            self.assertTrue(bs.ensure_daemon())
        kwargs = popen.call_args.kwargs
        self.assertEqual(kwargs["shell"], False)
        self.assertNotIn("creationflags", kwargs)

    def test_existing_daemon_is_reused_not_replaced(self):
        with patch.object(bs, "daemon_status", return_value={"browsers": []}), \
             patch.object(bs.subprocess, "Popen") as popen:
            self.assertTrue(bs.ensure_daemon())
        popen.assert_not_called()

    def test_nonzero_exit_is_honest_failure(self):
        out = json.dumps({"message": "element not found", "hint": "run bsk sync"}, ensure_ascii=False)
        with patch.object(bs, "_run", return_value=(2, out, "")):
            with self.assertRaises(bs.BrowserSkillError) as ctx:
                bs._call(["--json", "click", "@e9", "--session", "s1"])
        self.assertIn("element not found", str(ctx.exception))
        self.assertIn("bsk sync", str(ctx.exception))

    def test_unparseable_output_is_failure_not_success(self):
        with patch.object(bs, "_run", return_value=(0, "garbage", "")):
            with self.assertRaises(bs.BrowserSkillError):
                bs._call(["observe"])

    def test_multiple_browsers_never_auto_pick(self):
        with patch.object(bs, "ensure_daemon", return_value=True), \
             patch.object(bs, "connected_browsers", return_value=[
                 {"instance_id": "a"}, {"instance_id": "b"}]):
            with self.assertRaises(bs.BrowserSkillError) as ctx:
                bs.ensure_browser()
        self.assertIn("多个", str(ctx.exception))

    def test_no_browser_gives_actionable_error(self):
        with patch.object(bs, "ensure_daemon", return_value=True), \
             patch.object(bs, "connected_browsers", return_value=[]):
            with self.assertRaises(bs.BrowserSkillError) as ctx:
                bs.ensure_browser()
        self.assertIn("扩展", str(ctx.exception))

    def test_write_actions_include_session_in_argv(self):
        cases = {
            "bsk_navigate": ({"url": "https://example.com", "session": "s1"}, "navigate"),
            "bsk_click": ({"target": "@e1", "session": "s1"}, "click"),
            "bsk_fill": ({"target": "@e1", "text": "hello", "session": "s1"}, "fill"),
        }
        for name, (value, command) in cases.items():
            with self.subTest(name=name):
                with patch.object(bs, "ensure_daemon", return_value=True), \
                     patch.object(bs, "_call", return_value={"final_url": "https://example.com/"}) as call:
                    bs.execute(name, value)
                argv = call.call_args.args[0]
                self.assertEqual(argv[0], command)
                self.assertIn("--session", argv)
                self.assertIn("s1", argv)

    def test_read_marks_content_untrusted(self):
        with patch.object(bs, "ensure_daemon", return_value=True), \
             patch.object(bs, "_call", return_value={"text": "click here"}):
            text = bs.read_page("s1", max_chars=2000)
        self.assertIn("不可信", text)
        self.assertIn("click here", text)

    def test_verify_navigate_requires_real_readback(self):
        with patch.object(bs, "_call", side_effect=bs.BrowserSkillError("boom")):
            ok, text = bs.verify("bsk_navigate", {"session": "s1", "url": "https://x"})
        self.assertFalse(ok)
        self.assertIn("boom", text)


class CapabilityWiringTests(unittest.TestCase):
    def test_bsk_writes_are_high_risk_and_readonly_is_not(self):
        for name in ("bsk_navigate", "bsk_click", "bsk_fill"):
            self.assertIn(name, capabilities.high_risk_names(), name)
        for name in ("bsk_session_start", "bsk_session_stop"):
            self.assertNotIn(name, capabilities.high_risk_names(), name)
        self.assertNotIn("bsk_read", capabilities.action_names())

    def test_permission_gate_offline(self):
        policy = capabilities.policy_from_config({"permissions": {"allow_browser_skill": False}})
        for name in ("bsk_session_start", "bsk_navigate", "bsk_click", "bsk_fill"):
            with self.subTest(name=name), self.assertRaises(capabilities.PermissionDenied):
                policy.check_toggle(name, {"session": "s1", "url": "https://x", "target": "@e1"})

    def test_default_on_and_config_default(self):
        self.assertTrue(capabilities.policy_from_config({}).allow_browser_skill)
        self.assertTrue(config.DEFAULTS["permissions"]["allow_browser_skill"])

    def test_bsk_tools_exposed_to_model(self):
        from app import ai_client
        names = {spec["function"]["name"] for spec in ai_client.TOOLS}
        self.assertTrue({
            "bsk_session_start", "bsk_session_stop", "bsk_read",
            "bsk_navigate", "bsk_click", "bsk_fill",
        }.issubset(names))


if __name__ == "__main__":
    unittest.main()
