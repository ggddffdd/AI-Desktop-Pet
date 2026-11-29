"""v0.73.0 QQ 邮箱集成（app/qq_mail.py）：纯逻辑函数单元测试。

云端沙箱/CI 无法连接真实 IMAP/SMTP 服务器，这里只覆盖不依赖网络的纯函数：
RFC2047 邮件头解析、收件人格式校验（含邮件头注入拦截）、HTML 正文剥标签、
权限闸（capabilities 四件套 validate/execute）。真机连接 QQ 邮箱服务器的
端到端行为需要用户本机验证，不在这个文件的覆盖范围内。
"""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import capabilities, qq_mail  # noqa: E402

T = "tests.test_v073_qq_mail"


class DecodeMimeWordsTests(unittest.TestCase):
    def test_empty_and_none(self):
        self.assertEqual(qq_mail._decode_mime_words(""), "")
        self.assertEqual(qq_mail._decode_mime_words(None), "")

    def test_plain_ascii_passthrough(self):
        self.assertEqual(qq_mail._decode_mime_words("Meeting Reminder"), "Meeting Reminder")

    def test_rfc2047_b_encoding_chinese(self):
        import base64
        raw = "=?utf-8?B?" + base64.b64encode("会议提醒".encode("utf-8")).decode() + "?="
        self.assertEqual(qq_mail._decode_mime_words(raw), "会议提醒")

    def test_rfc2047_q_encoding_chinese(self):
        raw = "=?utf-8?Q?=E4=BC=9A=E8=AE=AE=E6=8F=90=E9=86=92?="
        self.assertEqual(qq_mail._decode_mime_words(raw), "会议提醒")

    def test_malformed_header_does_not_raise(self):
        # decode_header 对畸形输入可能抛异常，必须有兜底，不能让读邮件列表整体失败。
        result = qq_mail._decode_mime_words("=?bogus-charset?Q?abc?=")
        self.assertIsInstance(result, str)


class ValidRecipientsTests(unittest.TestCase):
    def test_single_string_recipient(self):
        result = qq_mail._valid_recipients("test@qq.com")
        self.assertEqual(result, [("", "test@qq.com")])

    def test_display_name_recipient(self):
        result = qq_mail._valid_recipients("张三 <test@qq.com>")
        self.assertEqual(result, [("张三", "test@qq.com")])

    def test_list_of_recipients(self):
        result = qq_mail._valid_recipients(["a@qq.com", "b@qq.com"])
        self.assertEqual([addr for _n, addr in result], ["a@qq.com", "b@qq.com"])

    def test_empty_raises(self):
        with self.assertRaises(ValueError):
            qq_mail._valid_recipients([])
        with self.assertRaises(ValueError):
            qq_mail._valid_recipients(None)

    def test_too_many_recipients_raises(self):
        many = [f"user{i}@qq.com" for i in range(qq_mail.MAX_RECIPIENTS + 1)]
        with self.assertRaises(ValueError):
            qq_mail._valid_recipients(many)

    def test_invalid_address_raises(self):
        with self.assertRaises(ValueError):
            qq_mail._valid_recipients("not-an-email")

    def test_header_injection_newline_rejected(self):
        with self.assertRaises(ValueError):
            qq_mail._valid_recipients("evil@qq.com\nBcc: secret@evil.com")

    def test_header_injection_carriage_return_rejected(self):
        with self.assertRaises(ValueError):
            qq_mail._valid_recipients("evil@qq.com\rBcc: secret@evil.com")


class ExtractBodyTests(unittest.TestCase):
    def _make_msg(self, plain=None, html=None):
        import email
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText

        if plain is not None and html is not None:
            msg = MIMEMultipart("alternative")
            msg.attach(MIMEText(plain, "plain", "utf-8"))
            msg.attach(MIMEText(html, "html", "utf-8"))
        elif plain is not None:
            msg = MIMEText(plain, "plain", "utf-8")
        else:
            msg = MIMEText(html, "html", "utf-8")
        return email.message_from_bytes(msg.as_bytes())

    def test_plain_text_preferred_over_html(self):
        msg = self._make_msg(plain="Hello World", html="<p>ignored</p>")
        self.assertEqual(qq_mail._extract_body(msg), "Hello World")

    def test_html_only_strips_tags(self):
        msg = self._make_msg(html="<html><body><p>你好，<b>世界</b>！</p></body></html>")
        body = qq_mail._extract_body(msg)
        self.assertNotIn("<", body)
        self.assertIn("你好", body)
        self.assertIn("世界", body)

    def test_empty_body_has_honest_placeholder(self):
        msg = self._make_msg(plain="   ")
        self.assertEqual(qq_mail._extract_body(msg), "（这封邮件没有可读的文字内容）")


class CredentialsTests(unittest.TestCase):
    def test_not_configured_when_no_separator(self):
        with patch("app.config.provider_key", return_value=""):
            address, code = qq_mail._credentials()
            self.assertIsNone(address)
            self.assertIsNone(code)

    def test_configured_parses_address_and_code(self):
        with patch("app.config.provider_key", return_value="me@qq.com||abcd1234efgh5678"):
            address, code = qq_mail._credentials()
            self.assertEqual(address, "me@qq.com")
            self.assertEqual(code, "abcd1234efgh5678")

    def test_is_configured_false_when_missing(self):
        with patch("app.config.provider_key", return_value=""):
            self.assertFalse(qq_mail.is_configured())

    def test_configured_address_never_leaks_auth_code(self):
        with patch("app.config.provider_key", return_value="me@qq.com||secret_code"):
            self.assertEqual(qq_mail.configured_address(), "me@qq.com")

    def test_configured_address_empty_when_not_configured(self):
        with patch("app.config.provider_key", return_value=""):
            self.assertEqual(qq_mail.configured_address(), "")

    def test_save_credentials_rejects_bad_address(self):
        with self.assertRaises(ValueError):
            qq_mail.save_credentials("not-an-email", "somecode")

    def test_save_credentials_rejects_empty_code(self):
        with self.assertRaises(ValueError):
            qq_mail.save_credentials("me@qq.com", "")


class SendMailCapabilityTests(unittest.TestCase):
    """send_mail 走 capabilities 四件套（qq_mail.py 自带引擎，不走 maintenance.py）。"""

    def test_registered_as_high_risk(self):
        self.assertTrue(capabilities.is_high_risk("send_mail"))

    def test_validate_requires_configuration(self):
        with patch("app.qq_mail.is_configured", return_value=False):
            with self.assertRaises(ValueError):
                capabilities.validate(
                    "send_mail",
                    {"to": ["a@qq.com"], "subject": "hi", "body": "body text"},
                )

    def test_validate_label_includes_recipient_subject_and_body(self):
        with patch("app.qq_mail.is_configured", return_value=True):
            label, value = capabilities.validate(
                "send_mail",
                {"to": ["a@qq.com"], "subject": "会议提醒", "body": "下午三点开会"},
            )
            self.assertIn("a@qq.com", label)
            self.assertIn("会议提醒", label)
            self.assertIn("下午三点开会", label)
            self.assertEqual(value["to"], ["a@qq.com"])

    def test_validate_rejects_empty_subject(self):
        with patch("app.qq_mail.is_configured", return_value=True):
            with self.assertRaises(ValueError):
                capabilities.validate(
                    "send_mail", {"to": ["a@qq.com"], "subject": "", "body": "x"}
                )

    def test_validate_rejects_empty_body(self):
        with patch("app.qq_mail.is_configured", return_value=True):
            with self.assertRaises(ValueError):
                capabilities.validate(
                    "send_mail", {"to": ["a@qq.com"], "subject": "x", "body": ""}
                )

    def test_execute_calls_send_mail_and_reports_recipients(self):
        value = {"to": ["a@qq.com"], "subject": "hi", "body": "hello"}
        fake_result = {"to": ["a@qq.com"], "subject": "hi", "sent_at": 0}
        with patch("app.qq_mail.send_mail", return_value=fake_result) as mock_send:
            label = capabilities.execute("send_mail", value)
            mock_send.assert_called_once_with(["a@qq.com"], "hi", "hello")
            self.assertIn("a@qq.com", label)

    def test_execute_wraps_qq_mail_error_as_runtime_error(self):
        with patch("app.qq_mail.send_mail", side_effect=qq_mail.QQMailError("连接失败")):
            with self.assertRaises(RuntimeError):
                capabilities.execute(
                    "send_mail", {"to": ["a@qq.com"], "subject": "hi", "body": "hello"}
                )

    def test_verify_does_not_claim_delivery_confirmed(self):
        current, note = capabilities.verify("send_mail", {"to": ["a@qq.com"]})
        self.assertIsNone(current)
        self.assertIn("无法进一步核实", note)


class PermissionGateTests(unittest.TestCase):
    """app/capabilities.py 的 PermissionPolicy 闸门：allow_send_mail 默认关。"""

    def test_default_policy_denies_send_mail(self):
        policy = capabilities.PermissionPolicy(allowed_apps=frozenset())
        with self.assertRaises(capabilities.PermissionDenied):
            policy.check_toggle("send_mail", {})

    def test_policy_from_config_respects_allow_send_mail_true(self):
        policy = capabilities.policy_from_config({"permissions": {"allow_send_mail": True}})
        policy.check_toggle("send_mail", {})  # 不应抛异常

    def test_policy_from_config_defaults_to_denied(self):
        policy = capabilities.policy_from_config({"permissions": {}})
        with self.assertRaises(capabilities.PermissionDenied):
            policy.check_toggle("send_mail", {})


if __name__ == "__main__":
    unittest.main()
