"""v0.58.0 阶段 2：软件档案（改坏必红）。"""
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import ai_client, app_profiles

FIVE = {"wechat", "excel", "edge", "explorer", "notepad"}


class AppProfileDataTests(unittest.TestCase):
    def test_first_five_apps_present(self):
        self.assertTrue(FIVE.issubset(app_profiles.PROFILES))

    def test_recipe_tools_all_exist(self):
        """档案只能引用真实存在的工具——工具改名/删掉而档案没跟上，这里必红。"""
        names = {spec["function"]["name"] for spec in ai_client.TOOLS}
        missing = app_profiles.recipe_tools() - names
        self.assertEqual(missing, set(), f"档案引用了不存在的工具：{missing}")

    def test_every_profile_complete(self):
        levels = {"L0", "L1", "L2", "L3", "L4"}
        for key, p in app_profiles.PROFILES.items():
            with self.subTest(app=key):
                self.assertTrue(p["route"] and set(p["route"]) <= levels)
                self.assertTrue(p["recipes"])
                self.assertTrue(p["verify"])
                self.assertTrue(p["forbidden"])
                for steps in p["recipes"].values():
                    self.assertTrue(steps)

    def test_never_send_or_pay_rules(self):
        wechat = " ".join(app_profiles.PROFILES["wechat"]["forbidden"])
        self.assertIn("发送", wechat)
        self.assertIn("支付", wechat)
        edge = " ".join(app_profiles.PROFILES["edge"]["forbidden"])
        self.assertIn("付款", edge)
        self.assertIn("密码", edge)

    def test_no_recipe_clicks_send_in_wechat(self):
        for steps in app_profiles.PROFILES["wechat"]["recipes"].values():
            for tool, note in steps:
                self.assertNotIn(tool, {"ui_click", "mouse_click"}, "微信路径不得包含点击（防误点发送）")


class AppProfileLookupTests(unittest.TestCase):
    def test_aliases(self):
        for query, key in (("微信", "wechat"), ("WeChat", "wechat"), ("weixin.exe", "wechat"),
                           ("表格", "excel"), ("Microsoft Edge", "edge"), ("资源管理器", "explorer"),
                           ("记事本", "notepad"), ("notepad", "notepad")):
            result = app_profiles.lookup(query)
            self.assertTrue(result["found"], query)
            self.assertEqual(result["app"], key, query)

    def test_unknown_app_not_guessed(self):
        result = app_profiles.lookup("某个没收录的软件")
        self.assertFalse(result["found"])
        self.assertIn("read_ui_tree", result["hint"])
        self.assertIn("微信", result["known"])

    def test_readonly_tool_dispatch(self):
        result = ai_client.run_readonly_tool("app_profile", {"app": "微信"})
        self.assertTrue(result["found"])
        self.assertEqual(result["route"], ["L3", "L2"])
        with self.assertRaises(ValueError):
            ai_client.run_readonly_tool("app_profile", {"app": ""})
        with self.assertRaises(ValueError):
            ai_client.run_readonly_tool("app_profile", {"app": "x" * 41})

    def test_tool_surface(self):
        specs = {s["function"]["name"]: s["function"] for s in ai_client.TOOLS}
        self.assertIn("app_profile", specs)
        params = specs["app_profile"]["parameters"]
        self.assertEqual(params["required"], ["app"])
        self.assertFalse(params["additionalProperties"])
        self.assertNotIn("app_profile", ai_client.SIDE_EFFECT_TOOLS)
        self.assertEqual(ai_client.tool_label("app_profile"), "查看软件档案")

    def test_prompt_law(self):
        self.assertIn("软件档案铁律", ai_client.SYSTEM_PROMPT)
        self.assertIn("app_profile", ai_client.SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
