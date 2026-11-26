"""v0.42.0：指代确认铁律 + 路径来源铁律 + 白名单拒绝信息带真实目录。

针对实录里「封面那张」被误判成换 02-封面.png、进而拼错用户名 t1460、
被拒后瞎搜并重建索引的整条误判链。代码侧能确定性保证的只有两件事：
1) 白名单拒绝信息给出真实根目录，让模型能自检出用户名拼错；
2) 系统提示词里两条铁律在位、且关键判据措辞不被误删。
"""
import unittest
from unittest.mock import patch

from app import ai_client
from app import file_ops


class WhitelistErrorMessageTests(unittest.TestCase):
    def test_reject_message_lists_real_allowed_roots(self):
        roots = [r"C:\Users\xyb\Desktop", r"C:\Users\xyb\Downloads"]
        with patch("app.file_ops.whitelist_roots", return_value=roots):
            with self.assertRaises(ValueError) as ctx:
                file_ops.check_in_whitelist(r"C:\Users\t1460\Downloads\x.png")
        msg = str(ctx.exception)
        for root in roots:
            self.assertIn(root, msg, f"拒绝信息应给出真实根目录 {root}")
        self.assertIn("xyb", msg)
        self.assertNotIn("t1460", msg.split("当前允许的真实目录")[0])

    def test_reject_message_points_to_search_files(self):
        with patch("app.file_ops.whitelist_roots", return_value=[r"C:\Users\xyb\Downloads"]):
            with self.assertRaises(ValueError) as ctx:
                file_ops.check_in_whitelist(r"C:\Users\t1460\Downloads\x.png")
        msg = str(ctx.exception)
        self.assertIn("search_files", msg)
        self.assertIn("不要自己拼用户名", msg)
        self.assertIn("不要用重建索引", msg)

    def test_legit_root_still_passes(self):
        with patch("app.file_ops.whitelist_roots", return_value=[r"C:\Users\xyb\Downloads"]):
            resolved = file_ops.check_in_whitelist(r"C:\Users\xyb\Downloads\x.png")
        self.assertTrue(resolved.lower().endswith("x.png"))

    def test_unrelated_path_still_rejected(self):
        with patch("app.file_ops.whitelist_roots", return_value=[r"C:\Users\xyb\Downloads"]):
            with self.assertRaises(ValueError):
                file_ops.check_in_whitelist(r"C:\Windows\System32\x.png")


class PromptGuardTests(unittest.TestCase):
    def test_reference_confirmation_rule_present(self):
        prompt = ai_client.SYSTEM_PROMPT
        self.assertIn("指代确认铁律", prompt)
        self.assertIn("这是确认不是改选", prompt)
        self.assertIn("不要换文件", prompt)
        self.assertIn("只有用户明说", prompt)
        self.assertIn("才改选", prompt)

    def test_reference_rule_forbids_invented_filename(self):
        prompt = ai_client.SYSTEM_PROMPT
        self.assertIn("01-封面", prompt)
        self.assertIn("02-封面", prompt)
        self.assertIn("不要凭空生成", prompt)

    def test_path_source_rule_present(self):
        prompt = ai_client.SYSTEM_PROMPT
        self.assertIn("文件路径铁律", prompt)
        self.assertIn("只能原样使用 search_files 返回的 path", prompt)
        self.assertIn("禁止自己拼用户名", prompt)

    def test_reindex_is_not_a_path_fix(self):
        prompt = ai_client.SYSTEM_PROMPT
        self.assertIn("改不了拼错的用户名", prompt)
        self.assertIn("别拿它当万能药", prompt)

    def test_new_rules_do_not_override_artificial_send(self):
        prompt = ai_client.SYSTEM_PROMPT
        # 新铁律不得放宽发送仍人工、权限闸门等既有约束
        self.assertIn("不放宽也不绕过任何权限闸门与人工发送规则", prompt)
        self.assertIn("说清与没说清是同一个判据的两面", prompt)

    def test_rules_reach_actual_messages(self):
        messages = ai_client.build_messages({}, "测试", history=[])
        self.assertIn("指代确认铁律", messages[0]["content"])
        self.assertIn("文件路径铁律", messages[0]["content"])


if __name__ == "__main__":
    unittest.main()
