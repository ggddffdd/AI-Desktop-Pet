# -*- coding: utf-8 -*-
"""v1.0.28：三档能力档案（app/capability_profiles.py）——首启向导写哪几个键。

判据：
1. 三档的键、标签、说明齐全；默认推荐「助手」；
2. 每档只改语音输入和 6 个软件操作权限，其余配置原样保留；
3. 任何一档都不碰受管浏览器、已登录浏览器、一次批准整条流水线、邮箱日历；
4. apply_to_config 返回新配置、不改入参；不认识的名字直接报错，不静默回退。
"""
import copy
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import capability_profiles as profiles

BASE = {
    "system": {"enable_voice_input": False, "enable_intent_recognition": True},
    "permissions": {
        "allow_browser": False,
        "allow_browser_skill": False,
        "allow_all_once": False,
        "allow_qq_mail": False,
        "allow_send_mail": False,
        "allow_qq_calendar": False,
        "allow_calendar_event": False,
        "allow_calendar_event_delete": False,
        "allow_end_process": False,
        "allow_temp_cleanup": True,
        "allow_ui_click": False,
        "allow_ui_select": False,
        "allow_ui_fill": False,
        "allow_send_hotkey": False,
        "allow_mouse_click": False,
        "allow_delegate_gui": False,
        "apps": ["notepad"],
        "future_engine_option": {"keep": True},
    },
    "custom_section": {"keep": True},
}


class ProfileShapeTests(unittest.TestCase):
    def test_three_profiles_with_labels_and_summaries(self):
        self.assertEqual([item[0] for item in profiles.choices()],
                         ["ask", "assistant", "full"])
        labels = [item[1] for item in profiles.choices()]
        self.assertEqual(labels, ["仅问答", "助手（推荐）", "全能"])
        for key, label, summary in profiles.choices():
            self.assertTrue(summary.strip(), key)
            self.assertIsNotNone(profiles.get(key))
            self.assertTrue(profiles.get(key).label)

    def test_default_is_assistant(self):
        self.assertEqual(profiles.DEFAULT_PROFILE, "assistant")
        self.assertIsNotNone(profiles.get(profiles.DEFAULT_PROFILE))

    def test_unknown_profile_is_an_error(self):
        self.assertIsNone(profiles.get("does-not-exist"))
        with self.assertRaises(ValueError):
            profiles.overrides("does-not-exist")
        with self.assertRaises(ValueError):
            profiles.apply_to_config(BASE, "does-not-exist")
        with self.assertRaises(ValueError):
            profiles.guided_task("does-not-exist")


class ProfileValuesTests(unittest.TestCase):
    def _applied(self, key):
        return profiles.apply_to_config(BASE, key)

    def test_ask_profile_keeps_voice_and_all_ui_writes_off(self):
        permissions = self._applied("ask")["permissions"]
        self.assertFalse(self._applied("ask")["system"]["enable_voice_input"])
        for key in ("allow_ui_click", "allow_ui_select", "allow_ui_fill",
                    "allow_send_hotkey", "allow_mouse_click", "allow_delegate_gui"):
            self.assertFalse(permissions[key], key)

    def test_assistant_turns_on_voice_and_ui_confirmation_but_not_mouse_or_delegation(self):
        applied = self._applied("assistant")
        self.assertTrue(applied["system"]["enable_voice_input"])
        for key in ("allow_ui_click", "allow_ui_select", "allow_ui_fill", "allow_send_hotkey"):
            self.assertTrue(applied["permissions"][key], key)
        self.assertFalse(applied["permissions"]["allow_mouse_click"])
        self.assertFalse(applied["permissions"]["allow_delegate_gui"])

    def test_full_adds_mouse_click_and_gui_delegation(self):
        applied = self._applied("full")
        self.assertTrue(applied["system"]["enable_voice_input"])
        for key in ("allow_ui_click", "allow_ui_select", "allow_ui_fill",
                    "allow_send_hotkey", "allow_mouse_click", "allow_delegate_gui"):
            self.assertTrue(applied["permissions"][key], key)

    def test_profile_never_touches_browser_workflow_mail_or_calendar(self):
        for key, _label, _summary in profiles.choices():
            applied = self._applied(key)
            for untouched in profiles.NEVER_TOUCHED:
                with self.subTest(profile=key, key=untouched):
                    self.assertFalse(applied["permissions"][untouched])
            self.assertNotIn("allow_browser", profiles.overrides(key)["permissions"])

    def test_unrelated_config_survives_untouched(self):
        for key, _label, _summary in profiles.choices():
            applied = self._applied(key)
            with self.subTest(profile=key):
                self.assertEqual(applied["custom_section"], {"keep": True})
                self.assertEqual(applied["permissions"]["apps"], ["notepad"])
                self.assertEqual(applied["permissions"]["future_engine_option"], {"keep": True})
                self.assertTrue(applied["system"]["enable_intent_recognition"])
                # 维护类权限不在档案管辖范围。
                self.assertFalse(applied["permissions"]["allow_end_process"])
                self.assertTrue(applied["permissions"]["allow_temp_cleanup"])

    def test_apply_returns_a_new_config_and_leaves_the_input_alone(self):
        original = copy.deepcopy(BASE)
        applied = profiles.apply_to_config(BASE, "full")
        self.assertIsNot(applied, BASE)
        self.assertEqual(BASE, original, "入参不能被子函数改掉")
        applied["permissions"]["apps"].append("calculator")
        self.assertEqual(BASE["permissions"]["apps"], ["notepad"])

    def test_missing_sections_are_created(self):
        applied = profiles.apply_to_config({}, "assistant")
        self.assertTrue(applied["system"]["enable_voice_input"])
        self.assertTrue(applied["permissions"]["allow_ui_click"])
        # 没有 permissions 段时也不该凭空塞别的键。
        self.assertEqual(sorted(applied["permissions"]),
                         sorted(["allow_send_hotkey", "allow_ui_click", "allow_ui_select",
                                 "allow_ui_fill", "allow_mouse_click", "allow_delegate_gui"]))


class GuidedTaskTests(unittest.TestCase):
    def test_action_profiles_get_a_first_task(self):
        self.assertEqual(profiles.guided_task("assistant"), "打开记事本")
        self.assertEqual(profiles.guided_task("full"), "打开记事本")

    def test_ask_profile_gets_no_task(self):
        self.assertEqual(profiles.guided_task("ask"), "")


if __name__ == "__main__":
    unittest.main()
