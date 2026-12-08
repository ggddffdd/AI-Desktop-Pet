"""v1.0.15 判据：像素级画面稳定等待 + 动作前后差异。

钉死的验收点（每条都对应一个真实踩过的坑）：
1. 稳定等待**绝不卡死动作**：超时也必须返回最后一帧并标 stable=False。
2. 抓帧抛错/返回空一律降级成 ok=False，**绝不抛出去打断动作**。
3. `max_wait=0` 也至少抓一帧就返回——不许无限循环。
4. 画面没静下来时 `screen_changed_reliable=False`：**动态画面差异恒为 True，
   绝不能假装这个信号能用来判断动作生效**（真机实测抖音播放时 1.2s 抓 8 帧
   仍不稳定）。
5. 窗口本身在动（动作前两帧就不同）时**不再白等稳定**，只抓一帧。
6. 只读动作不抓基线；会改画面的动作必须传基线。
7. 任何失败都不阻断动作（截图留证是证据，不是动作前提）。
"""
import base64
import io
import unittest
from unittest import mock

from app import frame_stability, ui_actions


def _data_url(image):
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=82, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _solid(width=120, height=90, color=(30, 60, 90)):
    from PIL import Image

    return Image.new("RGB", (width, height), color)


class FramesIdenticalTests(unittest.TestCase):
    def test_identical_strings_are_identical(self):
        self.assertTrue(frame_stability.frames_identical("A", "A"))

    def test_different_strings_are_not_identical(self):
        self.assertFalse(frame_stability.frames_identical("A", "B"))

    def test_empty_frames_never_count_as_identical(self):
        # 空帧"相等"会让稳定等待在没截到图时误判稳定。
        for a, b in (("", ""), (None, None), ("A", ""), ("", "A"), (None, "A")):
            with self.subTest(a=a, b=b):
                self.assertFalse(frame_stability.frames_identical(a, b))


class ChangedRatioTests(unittest.TestCase):
    def test_same_image_ratio_is_zero(self):
        url = _data_url(_solid())
        self.assertEqual(frame_stability.changed_ratio(url, url), 0.0)

    def test_changed_block_ratio_matches_area(self):
        from PIL import ImageDraw

        before = _solid(200, 200)
        after = before.copy()
        ImageDraw.Draw(after).rectangle((0, 0, 20, 20), fill=(255, 0, 0))
        ratio = frame_stability.changed_ratio(_data_url(before), _data_url(after))
        self.assertIsNotNone(ratio)
        # 20x20 / 200x200 = 1%
        self.assertAlmostEqual(ratio, 0.01, delta=0.004)

    def test_size_mismatch_returns_none_not_guess(self):
        a = _data_url(_solid(100, 100))
        b = _data_url(_solid(120, 90))
        self.assertIsNone(frame_stability.changed_ratio(a, b))

    def test_undecodable_input_returns_none(self):
        url = _data_url(_solid())
        self.assertIsNone(frame_stability.changed_ratio(url, "data:image/jpeg;base64,@@@"))
        self.assertIsNone(frame_stability.changed_ratio("not-a-data-url", url))

    def test_empty_input_returns_none(self):
        url = _data_url(_solid())
        self.assertIsNone(frame_stability.changed_ratio(None, url))
        self.assertIsNone(frame_stability.changed_ratio(url, ""))
        self.assertIsNone(frame_stability.changed_ratio("", ""))


class CompareFramesTests(unittest.TestCase):
    def test_missing_baseline_is_unknown_not_unchanged(self):
        # 没有基线时绝不能报"没变化"——那等于谎称动作没生效。
        for before, after in ((None, "A"), ("A", None), (None, None)):
            with self.subTest(before=before, after=after):
                out = frame_stability.compare_frames(before, after)
                self.assertFalse(out["known"])
                self.assertIsNone(out["screen_changed"])

    def test_identical_frames_report_no_change(self):
        out = frame_stability.compare_frames("A", "A")
        self.assertTrue(out["known"])
        self.assertFalse(out["screen_changed"])
        self.assertEqual(out["changed_ratio"], 0.0)

    def test_changed_frames_report_change_with_ratio(self):
        from PIL import ImageDraw

        before = _solid(200, 200)
        after = before.copy()
        ImageDraw.Draw(after).rectangle((0, 0, 20, 20), fill=(255, 0, 0))
        out = frame_stability.compare_frames(_data_url(before), _data_url(after))
        self.assertTrue(out["known"])
        self.assertTrue(out["screen_changed"])
        self.assertGreater(out["changed_ratio"], 0.0)

    def test_size_mismatch_is_changed_but_ratio_unknown(self):
        a = _data_url(_solid(100, 100))
        b = _data_url(_solid(120, 90))
        out = frame_stability.compare_frames(a, b)
        self.assertTrue(out["screen_changed"], "尺寸变了就是变了，不能报没变化")
        self.assertIsNone(out["changed_ratio"])
        self.assertTrue(out["reason"], "算不出占比必须说明原因")


class WaitForStableTests(unittest.TestCase):
    def test_two_identical_frames_are_stable(self):
        frames = iter(["A", "A"])
        out = frame_stability.wait_for_stable(
            lambda: next(frames, "A"), max_wait=1.0, interval=0.0, sleep=lambda _s: None)
        self.assertTrue(out["ok"])
        self.assertTrue(out["stable"])
        self.assertEqual(out["frame"], "A")

    def test_never_stable_times_out_but_still_returns_frame(self):
        counter = {"n": 0}

        def forever():
            counter["n"] += 1
            return f"frame{counter['n']}"

        out = frame_stability.wait_for_stable(
            forever, max_wait=0.3, interval=0.05, sleep=lambda _s: None)
        self.assertTrue(out["ok"], "超时不等于失败——动作不能被卡住")
        self.assertFalse(out["stable"], "没静下来必须如实标 unstable")
        self.assertTrue(out["frame"], "超时也必须返回最后一帧")
        self.assertGreater(counter["n"], 1)

    def test_capture_exception_degrades_without_raising(self):
        def boom():
            raise RuntimeError("截不到")

        out = frame_stability.wait_for_stable(boom, max_wait=1.0)
        self.assertFalse(out["ok"])
        self.assertIn("RuntimeError", out["error"])
        self.assertIsNone(out["frame"])

    def test_empty_capture_degrades(self):
        out = frame_stability.wait_for_stable(lambda: None, max_wait=0.2)
        self.assertFalse(out["ok"])
        self.assertTrue(out["error"])

    def test_zero_max_wait_returns_after_one_frame(self):
        calls = {"n": 0}

        def capture():
            calls["n"] += 1
            return f"f{calls['n']}"

        out = frame_stability.wait_for_stable(
            capture, max_wait=0.0, interval=0.0, sleep=lambda _s: None)
        self.assertTrue(out["ok"])
        self.assertEqual(calls["n"], 1, "max_wait=0 也只抓一帧，不许死循环")
        self.assertFalse(out["stable"])

    def test_stable_frames_requires_consecutive_match(self):
        # A B B：中间变过一次，最后两帧才一致 → 必须等到 B B 才算稳定。
        frames = iter(["A", "B", "B"])
        out = frame_stability.wait_for_stable(
            lambda: next(frames, "B"), max_wait=2.0, interval=0.0,
            sleep=lambda _s: None)
        self.assertTrue(out["stable"])
        self.assertEqual(out["frame"], "B")
        self.assertGreaterEqual(out["frames"], 3)

    def test_respects_deadline_with_injected_clock(self):
        ticks = iter([0.0, 0.1, 0.2, 0.3, 0.4, 5.0, 5.1, 5.2])
        counter = {"n": 0}

        def changing():
            counter["n"] += 1
            return f"changing{counter['n']}"

        out = frame_stability.wait_for_stable(
            changing, max_wait=1.0, interval=0.1,
            sleep=lambda _s: None, clock=lambda: next(ticks, 5.2))
        self.assertFalse(out["stable"])
        self.assertTrue(out["ok"])


class CaptureBaselineTests(unittest.TestCase):
    def test_static_window_is_not_dynamic(self):
        with mock.patch.object(ui_actions.environment, "_capture_window_data_url",
                               return_value="SAME"):
            base = ui_actions._capture_baseline(1234)
        self.assertIsNotNone(base)
        self.assertEqual(base["frame"], "SAME")
        self.assertFalse(base["dynamic"])

    def test_moving_window_is_marked_dynamic(self):
        frames = iter(["A", "B"])
        with mock.patch.object(ui_actions.environment, "_capture_window_data_url",
                               side_effect=lambda _h: next(frames, "C")):
            base = ui_actions._capture_baseline(1234)
        self.assertTrue(base["dynamic"], "动作前两帧就不同 = 窗口本身在动")

    def test_failure_returns_none_and_never_raises(self):
        with mock.patch.object(ui_actions.environment, "_capture_window_data_url",
                               side_effect=RuntimeError("截不到")):
            base = ui_actions._capture_baseline(1234)
        self.assertIsNone(base, "基线失败绝不能阻断动作")


class CaptureEvidenceTests(unittest.TestCase):
    def _evidence(self, frames, baseline):
        with mock.patch.object(ui_actions.environment, "_capture_window_data_url",
                               side_effect=lambda _h: next(frames, frames_last(frames))):
            return ui_actions._capture_evidence(1234, baseline=baseline)

    def test_no_baseline_has_no_diff_fields(self):
        frames = iter(["A", "A"])
        with mock.patch.object(ui_actions.environment, "_capture_window_data_url",
                               side_effect=lambda _h: next(frames, "A")):
            ev = ui_actions._capture_evidence(1234)
        self.assertTrue(ev["ok"])
        self.assertIn("image", ev)
        self.assertNotIn("screen_changed", ev, "没有基线就不许凭空报差异")
        self.assertNotIn("screen_changed_reliable", ev)

    def test_stable_window_reports_reliable_diff(self):
        # 用真 data URL：占比算得出来才算"可靠"，假字符串解码失败会被如实判不可靠。
        from PIL import ImageDraw

        before = _solid(200, 200)
        after = before.copy()
        ImageDraw.Draw(after).rectangle((0, 0, 20, 20), fill=(255, 0, 0))
        base = {"frame": _data_url(before), "dynamic": False}
        frames = iter([_data_url(after), _data_url(after)])
        with mock.patch.object(ui_actions.environment, "_capture_window_data_url",
                               side_effect=lambda _h: next(frames, _data_url(after))):
            ev = ui_actions._capture_evidence(1234, baseline=base)
        self.assertTrue(ev["ok"])
        self.assertTrue(ev["stable"])
        self.assertTrue(ev["screen_changed"])
        self.assertTrue(ev["screen_changed_reliable"],
                        "画面静下来且能算出占比时，信号才可靠")

    def test_dynamic_window_skips_waiting(self):
        base = {"frame": "BEFORE", "dynamic": True}
        calls = {"n": 0}

        def capture(_h):
            calls["n"] += 1
            return "AFTER"

        with mock.patch.object(ui_actions.environment, "_capture_window_data_url",
                               side_effect=capture):
            ev = ui_actions._capture_evidence(1234, baseline=base)
        self.assertTrue(ev["ok"])
        self.assertTrue(ev["dynamic_window"])
        self.assertFalse(ev["stable"])
        self.assertEqual(ev["frames"], 1, "动态窗口只抓一帧，不许白等")
        self.assertEqual(ev["waited_ms"], 0)
        self.assertEqual(calls["n"], 1, "动态窗口不应触发稳定连拍")
        self.assertFalse(ev["screen_changed_reliable"],
                         "动态画面的差异恒为 True，绝不能标成可靠")

    def test_unstable_window_marks_diff_unreliable(self):
        base = {"frame": "BEFORE", "dynamic": False}
        counter = {"n": 0}

        def capture(_h):
            counter["n"] += 1
            return f"f{counter['n']}"

        with mock.patch.object(ui_actions.environment, "_capture_window_data_url",
                               side_effect=capture):
            ev = ui_actions._capture_evidence(1234, baseline=base)
        self.assertTrue(ev["ok"], "超时不阻断动作")
        self.assertFalse(ev["stable"])
        self.assertFalse(ev["screen_changed_reliable"],
                         "画面没静下来时差异没有信息量，必须标不可靠")

    def test_capture_failure_degrades_without_raising(self):
        with mock.patch.object(ui_actions.environment, "_capture_window_data_url",
                               side_effect=RuntimeError("截不到")):
            ev = ui_actions._capture_evidence(1234)
        self.assertFalse(ev["ok"])
        self.assertIn("reason", ev)

    def test_baseline_none_is_tolerated(self):
        frames = iter(["A", "A"])
        with mock.patch.object(ui_actions.environment, "_capture_window_data_url",
                               side_effect=lambda _h: next(frames, "A")):
            ev = ui_actions._capture_evidence(1234, baseline=None)
        self.assertTrue(ev["ok"])
        self.assertNotIn("screen_changed", ev)


def frames_last(frames):
    return "A"


class WiringTests(unittest.TestCase):
    """源码级接线：会改画面的动作必须传基线，只读动作不许传。"""

    def setUp(self):
        with open("app/ui_actions.py", encoding="utf-8") as fh:
            self.src = fh.read()

    def test_mutating_actions_pass_baseline(self):
        for fn in ("_execute_ui_click", "_execute_ui_select", "_execute_ui_fill",
                   "_execute_mouse_click", "_execute_send_hotkey",
                   "_execute_click_text_in_window",
                   "_execute_open_chat_conversation",
                   "_execute_search_chat_conversation"):
            with self.subTest(fn=fn):
                start = self.src.index(f"def {fn}(")
                end = self.src.index("\ndef ", start + 1)
                body = self.src[start:end]
                self.assertIn("_capture_baseline(", body,
                              f"{fn} 会改画面，必须先抓动作前基线")
                self.assertIn("baseline=frame_baseline", body,
                              f"{fn} 必须把基线传给证据截图")

    def test_read_only_action_does_not_capture_baseline(self):
        start = self.src.index("def _execute_find_text(")
        end = self.src.index("\ndef ", start + 1)
        body = self.src[start:end]
        self.assertNotIn("_capture_baseline(", body,
                         "只读动作不改画面，抓基线是白费一次截图")

    def test_evidence_still_called_by_name(self):
        # 既有判据（v1.0.13）依赖调用点字面形式，别改掉。
        self.assertIn("_capture_evidence(", self.src)

    def test_module_imports_frame_stability(self):
        # 不按行号定位（改文件就会漂），直接查导入语句本身。
        self.assertIn("from . import environment, frame_stability", self.src)


if __name__ == "__main__":
    unittest.main()
