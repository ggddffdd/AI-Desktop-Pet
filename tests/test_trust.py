"""P2 会话信任引擎的行为级测试。

判据重点：N 次达阈值才免问、高风险永不免、拒绝不计数、重启态清零。
"""
import unittest

from app import trust


class TrustStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = trust.TrustStore(
            threshold=3,
            high_risk={"type_text", "ui_click", "clean_temp_files"},
        )

    def test_default_threshold_is_three(self):
        self.assertEqual(trust.DEFAULT_THRESHOLD, 3)

    def test_not_trusted_before_threshold(self):
        for _ in range(2):
            self.assertFalse(self.store.record("open_app", True))
        self.assertFalse(self.store.is_trusted("open_app"))

    def test_trusted_exactly_at_threshold(self):
        self.assertFalse(self.store.record("open_app", True))
        self.assertFalse(self.store.record("open_app", True))
        self.assertTrue(self.store.record("open_app", True))   # 第 3 次刚达成
        self.assertTrue(self.store.is_trusted("open_app"))
        self.assertFalse(self.store.record("open_app", True))   # 之后不再"刚达成"

    def test_rejected_does_not_count(self):
        self.store.record("open_app", True)
        self.store.record("open_app", False)   # 取消
        self.store.record("open_app", False)   # 拒绝
        self.assertEqual(self.store.count("open_app"), 1)
        self.assertFalse(self.store.is_trusted("open_app"))
        self.assertEqual(self.store.remaining("open_app"), 2)

    def test_high_risk_never_trusted_even_after_many_confirms(self):
        for _ in range(50):
            self.assertFalse(self.store.record("type_text", True))
        self.assertFalse(self.store.is_trusted("type_text"))
        self.assertIsNone(self.store.remaining("type_text"))
        self.assertEqual(self.store.count("type_text"), 50)

    def test_high_risk_ui_click_never_trusted(self):
        for _ in range(10):
            self.store.record("ui_click", True)
        self.assertFalse(self.store.is_trusted("ui_click"))

    def test_counts_are_per_action(self):
        for _ in range(3):
            self.store.record("open_app", True)
        self.assertTrue(self.store.is_trusted("open_app"))
        self.assertFalse(self.store.is_trusted("focus_app"))
        self.assertEqual(self.store.count("focus_app"), 0)

    def test_reset_clears_all_state(self):
        for _ in range(3):
            self.store.record("open_app", True)
        self.store.record("type_text", True)
        self.assertTrue(self.store.is_trusted("open_app"))
        self.store.reset()
        self.assertFalse(self.store.is_trusted("open_app"))
        self.assertEqual(self.store.count("open_app"), 0)
        self.assertEqual(self.store.count("type_text"), 0)
        self.assertEqual(self.store.snapshot()["trusted"], [])

    def test_remaining_counts_down(self):
        self.assertEqual(self.store.remaining("open_app"), 3)
        self.store.record("open_app", True)
        self.assertEqual(self.store.remaining("open_app"), 2)
        self.store.record("open_app", True)
        self.store.record("open_app", True)
        self.assertEqual(self.store.remaining("open_app"), 0)


class NewSessionStoreTests(unittest.TestCase):
    def test_high_risk_set_injected_from_actions(self):
        store = trust.new_session_store({})
        for name in ("type_text", "ui_click", "clean_temp_files", "mouse_click"):
            self.assertTrue(store.is_high_risk(name), name)

    def test_default_enabled_threshold_three(self):
        store = trust.new_session_store({})
        self.assertEqual(store.threshold, 3)

    def test_disabled_store_never_trusts(self):
        cfg = {"permissions": {"allow_session_trust": False}}
        store = trust.new_session_store(cfg)
        for _ in range(20):
            self.assertFalse(store.record("open_app", True))
        self.assertFalse(store.is_trusted("open_app"))

    def test_custom_threshold(self):
        cfg = {"permissions": {"trust_threshold": 2}}
        store = trust.new_session_store(cfg)
        # v0.53.0：open_app 已是高风险，信任记账判据用 normal 的 focus_app。
        self.assertFalse(store.record("focus_app", True))
        self.assertTrue(store.record("focus_app", True))

    def test_threshold_clamped_to_range(self):
        cfg = {"permissions": {"trust_threshold": 0}}
        self.assertEqual(trust.new_session_store(cfg).threshold, 1)
        cfg = {"permissions": {"trust_threshold": 9999}}
        self.assertEqual(trust.new_session_store(cfg).threshold, 99)


if __name__ == "__main__":
    unittest.main()
