# -*- coding: utf-8 -*-
"""v1.0.45 P2：高危动作确认框不认语音批准（Opensky 借鉴）。"""
import os
import unittest
from unittest.mock import patch

from app import voice_control


class VoiceHighRiskPolicyTests(unittest.TestCase):
    def test_high_risk_default_forbids_voice(self):
        with patch("app.capabilities.is_high_risk", return_value=True):
            self.assertFalse(voice_control.voice_allowed_for_action("mouse_click", {}))
            self.assertFalse(voice_control.voice_allowed_for_action("delete_file", None))
            self.assertFalse(voice_control.voice_allowed_for_action(
                "mouse_click", {"system": {"voice_approve_high_risk": False}}))

    def test_high_risk_switch_restores_voice(self):
        with patch("app.capabilities.is_high_risk", return_value=True):
            self.assertTrue(voice_control.voice_allowed_for_action(
                "mouse_click", {"system": {"voice_approve_high_risk": True}}))

    def test_low_risk_keeps_voice(self):
        with patch("app.capabilities.is_high_risk", return_value=False):
            self.assertTrue(voice_control.voice_allowed_for_action("read_ui_tree", {}))
            self.assertTrue(voice_control.voice_allowed_for_action(
                "open_app", {"system": {"voice_approve_high_risk": False}}))

    def test_unknown_risk_fails_closed(self):
        with patch("app.capabilities.is_high_risk", side_effect=RuntimeError("boom")):
            self.assertFalse(voice_control.voice_allowed_for_action("whatever", {}))

    def test_default_config_value(self):
        from app import config as cfg
        self.assertIs(cfg.DEFAULTS["system"]["voice_approve_high_risk"], False)


class ConfirmGateVoiceFlagTests(unittest.TestCase):
    def test_default_allows_voice_for_backward_compat(self):
        gate = voice_control.ConfirmGate()
        token = gate.begin("spoken", lambda approved: None)
        self.assertTrue(gate.voice_allowed(token))
        self.assertTrue(gate.resolve(token, True, "voice"))

    def test_flag_recorded_and_cleared(self):
        gate = voice_control.ConfirmGate()
        token = gate.begin("high risk", lambda approved: None, voice_allowed=False)
        self.assertFalse(gate.voice_allowed(token))
        self.assertTrue(gate.is_active(token))
        self.assertTrue(gate.resolve(token, False, "voice"))
        self.assertFalse(gate.is_active(token))
        self.assertTrue(gate.voice_allowed(token), "已注销 token 默认放行（兼容旧调用）")


class MainWiringSourceTests(unittest.TestCase):
    def test_high_risk_voice_guard_wired_in_main(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "main.py"), encoding="utf-8") as handle:
            src = handle.read()
        self.assertIn("if not confirm_gate.voice_allowed(token):", src)
        self.assertIn("voice_ok = voice_control.voice_allowed_for_action(name, cfg.load())", src)
        self.assertIn("confirm_token = _arm_confirmation(box, spoken, False, voice_allowed=voice_ok)",
                      src)
        self.assertIn("voice_allowed=voice_allowed)", src)
        self.assertIn("语音应答不生效", src)


if __name__ == "__main__":
    unittest.main()
