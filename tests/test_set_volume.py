"""v0.79.0 精确音量（set_volume）回归判据。

- 纯逻辑：level 校验、validate/revalidate、风险分级、撤销文案、undo 凭据读取，
  全部 mock 掉 pycaw，不依赖声音设备。
- 真机：读写默认扬声器一次并还原，验证 pycaw 契约真的能生效（非 mock）。
  无声音设备/沙箱禁用时跳过，不让全量测试变红。
"""
import os
import unittest
from unittest import mock

from app import actions, capabilities, system_volume, undo_prompt


class VolumeLogicTests(unittest.TestCase):
    def test_clamp_level_accepts_bounds_and_integers(self):
        self.assertEqual(system_volume.clamp_level(0), 0)
        self.assertEqual(system_volume.clamp_level(30), 30)
        self.assertEqual(system_volume.clamp_level(100), 100)
        self.assertEqual(system_volume.clamp_level("45"), 45)

    def test_clamp_level_rejects_bad_values(self):
        for bad in (-1, 101, "x", None, True, 30.5, 1e9):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                system_volume.clamp_level(bad)

    def test_validate_returns_label_and_normalized_value(self):
        label, value = actions.validate("set_volume", {"level": 30})
        self.assertIn("30%", label)
        self.assertEqual(value, {"level": 30})

    def test_validate_rejects_out_of_range(self):
        with self.assertRaises(ValueError):
            actions.validate("set_volume", {"level": 200})

    def test_revalidate_ignores_result_backup(self):
        # 复核只认 level，避免撤销凭据（result.backup）混进目标比对。
        label, value = actions.revalidate(
            "set_volume", {"level": 30, "result": {"backup": "49"}}
        )
        self.assertEqual(value, {"level": 30})

    def test_tool_spec_has_level_bounds(self):
        spec = next(
            item for item in capabilities._ACTION_TOOL_SPECS
            if item["function"]["name"] == "set_volume"
        )
        params = spec["function"]["parameters"]
        self.assertEqual(params["required"], ["level"])
        self.assertEqual(params["properties"]["level"]["minimum"], 0)
        self.assertEqual(params["properties"]["level"]["maximum"], 100)

    def test_risk_is_normal_and_undoable(self):
        self.assertFalse(capabilities.is_high_risk("set_volume"))
        self.assertTrue(capabilities.has_undo("set_volume"))

    def test_execute_sets_and_returns_old_value_as_backup(self):
        with mock.patch.object(system_volume, "get_volume", side_effect=[49, 30]), \
             mock.patch.object(system_volume, "set_volume", return_value=30) as setv:
            result = actions.execute("set_volume", {"level": 30})
        setv.assert_called_once_with(30)
        self.assertEqual(result["backup"], "49")
        self.assertIn("49%", result["message"])
        self.assertIn("30%", result["message"])

    def test_execute_does_not_swallow_com_error(self):
        with mock.patch.object(system_volume, "get_volume", side_effect=RuntimeError("无法读取当前音量")):
            with self.assertRaises(RuntimeError):
                actions.execute("set_volume", {"level": 30})

    def test_verify_reads_back_and_compares(self):
        with mock.patch.object(system_volume, "get_volume", return_value=30):
            ok, note = actions.verify("set_volume", {"level": 30})
        self.assertTrue(ok)
        self.assertIn("30%", note)

    def test_verify_reports_mismatch(self):
        with mock.patch.object(system_volume, "get_volume", return_value=55):
            ok, note = actions.verify("set_volume", {"level": 30})
        self.assertFalse(ok)
        self.assertIn("55%", note)

    def test_undo_restores_old_value(self):
        with mock.patch.object(system_volume, "set_volume", return_value=49) as setv:
            message = actions.undo(
                "set_volume", {"level": 30, "result": {"backup": "49"}}
            )
        setv.assert_called_once_with(49)
        self.assertIn("49%", message)

    def test_undo_refuses_without_backup(self):
        with self.assertRaises(ValueError):
            actions.undo("set_volume", {"level": 30})

    def test_undo_refuses_bad_backup(self):
        with self.assertRaises(ValueError):
            actions.undo("set_volume", {"level": 30, "result": {"backup": "??"}})

    def test_undo_prompt_needs_backup(self):
        self.assertIsNone(undo_prompt.undo_prompt("set_volume", {"level": 30}))
        title, text = undo_prompt.undo_prompt(
            "set_volume", {"level": 30, "result": {"backup": "49"}}
        )
        self.assertIn("49%", text)


class VolumeLiveTests(unittest.TestCase):
    """真库读写：验证 pycaw 契约确实能改系统音量，用完还原。"""

    def test_live_roundtrip_restores_original(self):
        if system_volume.DISABLE_VOLUME:
            self.skipTest("本机禁用音量控制")
        try:
            old = system_volume.get_volume()
        except Exception as exc:
            self.skipTest("无可用声音设备: %s" % exc)
        target = 37 if old != 37 else 38
        try:
            actual = system_volume.set_volume(target)
            self.assertEqual(actual, target)
            self.assertEqual(system_volume.get_volume(), target)
        finally:
            system_volume.set_volume(old)
        self.assertEqual(system_volume.get_volume(), old)


if __name__ == "__main__":
    unittest.main()
