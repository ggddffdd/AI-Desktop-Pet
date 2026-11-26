# -*- coding: utf-8 -*-
"""v0.50.0 屏幕文字定位判据（纯逻辑 + 真库，改坏必红）。

覆盖 app/screen_text.py（归一化、打分、坐标换算、区域筛选、按位置归堆比较）
与 app/ocr.py 的 recognize_with_boxes（带坐标识别，含 winsdk 真识别）。
"""
import asyncio
import io
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import ocr, screen_text  # noqa: E402


def line(text, x, y, w=100, h=24):
    return {"text": text, "x": x, "y": y, "w": w, "h": h, "cx": x + w // 2, "cy": y + h // 2}


class NormalizeTests(unittest.TestCase):
    def test_strips_spaces_and_lowercases(self):
        self.assertEqual(screen_text.normalize_text("小 易 Work\n先锋"), "小易work先锋")

    def test_fullwidth_to_ascii(self):
        self.assertEqual(screen_text.normalize_text("搜索（3）"), "搜索(3)")

    def test_none_and_number(self):
        self.assertEqual(screen_text.normalize_text(None), "")
        self.assertEqual(screen_text.normalize_text(42), "42")


class ValidateTargetTests(unittest.TestCase):
    def test_accepts_and_strips(self):
        self.assertEqual(screen_text.validate_target_name("  文件传输助手 "), "文件传输助手")

    def test_rejects_empty_non_string_control_too_long(self):
        with self.assertRaisesRegex(screen_text.ScreenTextError, "要找哪个会话"):
            screen_text.validate_target_name("   ")
        with self.assertRaisesRegex(screen_text.ScreenTextError, "字符串"):
            screen_text.validate_target_name(123)
        with self.assertRaisesRegex(screen_text.ScreenTextError, "控制字符"):
            screen_text.validate_target_name("群\x01名")
        with self.assertRaisesRegex(screen_text.ScreenTextError, "过长"):
            screen_text.validate_target_name("名" * 81)


class ScoreTests(unittest.TestCase):
    def test_equal_is_one(self):
        self.assertEqual(screen_text.score_pair("一群", "一 群"), 1.0)

    def test_short_tail_counts_as_near_full(self):
        self.assertEqual(screen_text.score_pair("工作群", "工作群(25)"), 0.95)

    def test_long_tail_is_not_near_full(self):
        self.assertLess(screen_text.score_pair("工作群", "工作群公告通知专用"), 0.8)

    def test_four_char_tail_still_counts(self):
        self.assertEqual(screen_text.score_pair("工作群", "工作群(25)"), 0.95)

    def test_one_char_difference_is_below_threshold(self):
        a = "小易Work先锋用户一群"
        b = "小易Work先锋用户二群"
        self.assertGreaterEqual(screen_text.score_pair(a, b), 0.85)
        self.assertLess(screen_text.score_pair(a, b), 0.95)

    def test_empty_scores_zero(self):
        self.assertEqual(screen_text.score_pair("", "x"), 0.0)
        self.assertEqual(screen_text.score_pair("x", None), 0.0)


class ToScreenTests(unittest.TestCase):
    def test_scalar_adds_origin_after_scaling(self):
        self.assertEqual(screen_text.to_screen(90, 300, 3), 330)

    def test_quad_adds_origin_to_both_axes(self):
        # 变异点：四元组分支漏加 origin 必须在这里变红。
        self.assertEqual(screen_text.to_screen((60, 30, 600, 60), (300, 200), 3), (320, 210, 200, 20))

    def test_zero_origin(self):
        self.assertEqual(screen_text.to_screen((60, 30, 600, 60), (0, 0), 2), (30, 15, 300, 30))

    def test_rejects_bad_scale_and_shape(self):
        with self.assertRaises(screen_text.ScreenTextError):
            screen_text.to_screen(10, 0, 0)
        with self.assertRaises(screen_text.ScreenTextError):
            screen_text.to_screen((1, 2, 3), 0, 2)


class NormalizeLinesTests(unittest.TestCase):
    def test_converts_box_and_drops_junk(self):
        raw = [
            {"text": "搜 索", "box": [60, 30, 100, 20]},
            {"text": "   ", "box": [0, 0, 10, 10]},
            {"text": "没框"},
            {"text": "零尺寸", "box": [0, 0, 0, 0]},
            None,
        ]
        out = screen_text.normalize_lines(raw, (300, 200), 2)
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0]["x"], out[0]["y"], out[0]["w"], out[0]["h"]), (330, 215, 50, 10))

    def test_bad_box_shape_dropped(self):
        self.assertEqual(screen_text.normalize_lines([{"text": "a", "box": [1, 2]}], (0, 0), 1), [])


class RegionTests(unittest.TestCase):
    def test_region_filter_keeps_center_inside(self):
        lines = [line("a", 0, 0), line("b", 500, 500)]
        out = screen_text.region_filter(lines, (0, 0, 200, 200))
        self.assertEqual([l["text"] for l in out], ["a"])
        self.assertEqual(screen_text.region_filter(lines, None), lines)

    def test_exclude_rects(self):
        lines = [line("搜索", 10, 10), line("一群", 10, 300)]
        out = screen_text.exclude_rects(lines, [(0, 0, 300, 100)])
        self.assertEqual([l["text"] for l in out], ["一群"])
        self.assertEqual(screen_text.exclude_rects(lines, []), lines)
        self.assertEqual(screen_text.exclude_rects(lines, [None]), lines)


class MatchTargetTests(unittest.TestCase):
    def test_finds_unique(self):
        m = screen_text.match_target([line("文件传输助手", 10, 10)], "文件传输助手")
        self.assertTrue(m["found"])
        self.assertFalse(m["ambiguous"])
        self.assertEqual(m["best"]["cx"], 60)

    def test_below_threshold_not_found_but_reports_candidate(self):
        m = screen_text.match_target([line("文亻制专输助手", 10, 10)], "文件传输助手")
        self.assertFalse(m["found"])
        self.assertEqual(m["candidates"][0]["text"], "文亻制专输助手")

    def test_ambiguous_when_two_rows_tie(self):
        lines = [line("工作群", 10, 10), line("工作群", 10, 100)]
        m = screen_text.match_target(lines, "工作群")
        self.assertFalse(m["found"])
        self.assertTrue(m["ambiguous"])

    def test_candidates_capped(self):
        lines = [line(f"群{i}", 10, 10 * i, w=20) for i in range(9)]
        m = screen_text.match_target(lines, "群")
        self.assertEqual(len(m["candidates"]), screen_text.MAX_CANDIDATES)

    def test_unrelated_text_not_reported(self):
        m = screen_text.match_target([line(" completely different words ", 0, 0)], "工作群")
        self.assertEqual(m["candidates"], [])
        self.assertIsNone(m["best"])


class ClusterTests(unittest.TestCase):
    def test_same_spot_grouped(self):
        a = line("一群", 10, 10)
        b = line("一 群", 12, 12)
        c = line("二群", 10, 200)
        groups = screen_text.cluster_lines([a, b, c])
        self.assertEqual([len(g) for g in groups], [2, 1])

    def test_match_clustered_prefers_row_with_fewer_differences(self):
        # 目标行带着认错的字（0.9167），邻行差两个字（0.833）——不应判成平手。
        # 三个倍数里只要有一个把目标行读对（1.0），就能压过只差一字的邻行（0.9167）。
        lines = [
            line("小易work先逄用户一群", 10, 10),
            line("小易Work先锋用户一群", 12, 10),
            line("小易work先滏用户一群", 11, 11),
            line("小易work先锋用户二群", 10, 100),
        ]
        m = screen_text.match_clustered(lines, "小易Work先锋用户一群")
        self.assertTrue(m["found"])
        self.assertFalse(m["ambiguous"])
        self.assertEqual(m["best"]["cy"], 22)
        self.assertEqual(m["votes"], 3)

    def test_match_clustered_ambiguous_when_target_row_always_misread(self):
        # 变异点：目标行所有读数都带错字、与邻行同分 → 必须判歧义而不是任选一行。
        lines = [
            line("小易work先逄用户一群", 10, 10),
            line("小易work先滏用户一群", 11, 11),
            line("小易Work先锋用户二群", 10, 100),
        ]
        m = screen_text.match_clustered(lines, "小易Work先锋用户一群")
        self.assertFalse(m["found"])
        self.assertTrue(m["ambiguous"])

    def test_single_exact_reading_is_enough(self):
        m = screen_text.match_clustered([line("老王", 0, 0, w=30)], "老王")
        self.assertTrue(m["found"])
        self.assertEqual(m["votes"], 1)

    def test_single_imperfect_reading_is_not_enough(self):
        m = screen_text.match_clustered([line("媳妇丿", 0, 0, w=30)], "媳妇儿")
        self.assertFalse(m["found"])

    def test_single_high_but_imperfect_reading_is_not_enough(self):
        # 相似度 0.92 已过阈值：挡住它的只能是「票数不足」，不是阈值。
        m = screen_text.match_clustered([line("小易work先逄用户一群", 0, 0)], "小易Work先锋用户一群")
        self.assertGreaterEqual(m["score"], screen_text.MIN_SCORE)
        self.assertEqual(m["votes"], 1)
        self.assertFalse(m["found"])

    def test_two_votes_with_misread_are_enough(self):
        lines = [line("小易work先逄用户一群", 10, 10), line("小易work先滏用户一群", 12, 10)]
        m = screen_text.match_clustered(lines, "小易Work先锋用户一群")
        self.assertTrue(m["found"])
        self.assertEqual(m["votes"], 2)

    def test_readings_collected(self):
        lines = [line("一群", 10, 10), line("一 群", 11, 11)]
        m = screen_text.match_clustered(lines, "一群")
        self.assertEqual(sorted(m["best"]["readings"]), sorted(["一群", "一 群"]))


class ScanTests(unittest.TestCase):
    def test_scan_calls_each_scale_and_merges(self):
        calls = []

        def recognizer(data):
            calls.append(len(data))
            return {"lines": [{"text": "搜 索", "box": [20, 10, 40, 8]}]}

        class FakeImage:
            width, height = 50, 40

            def save(self, buffer, format=None):
                buffer.write(b"png")

        def upscaler(image, scale):
            return FakeImage()

        result = screen_text.scan(FakeImage(), (100, 50), scales=(1, 2), recognizer=recognizer, upscaler=upscaler)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result["bounds"], (100, 50, 50, 40))
        self.assertEqual((result["by_scale"][1][0]["x"], result["by_scale"][1][0]["w"]), (120, 40))
        self.assertEqual((result["by_scale"][2][0]["x"], result["by_scale"][2][0]["w"], result["by_scale"][2][0]["cx"]), (110, 20, 120))

    def test_scan_requires_engine_and_valid_scales(self):
        with self.assertRaises(screen_text.ScreenTextError):
            screen_text.scan(None, recognizer=None, upscaler=None)
        with self.assertRaises(screen_text.ScreenTextError):
            screen_text.scan(None, recognizer=lambda d: {}, upscaler=lambda i, s: i, scales=())
        with self.assertRaises(screen_text.ScreenTextError):
            screen_text.scan(None, recognizer=lambda d: {}, upscaler=lambda i, s: i, scales=(0,))


class LocateTests(unittest.TestCase):
    def setUp(self):
        self.scan = {
            "bounds": (0, 0, 1000, 800),
            "by_scale": {
                2: [line("搜索", 10, 10, w=40, h=20), line("工作群", 10, 100, w=60, h=20), line("工作群", 700, 100, w=60, h=20)],
                3: [line("搜 索", 11, 11, w=40, h=20), line("工作群", 10, 101, w=60, h=20), line("工作群", 700, 101, w=60, h=20)],
                4: [line("搜索", 12, 12, w=40, h=20), line("工作群", 12, 100, w=60, h=20), line("工作群", 700, 100, w=60, h=20)],
            },
        }

    def test_ambiguous_without_region(self):
        self.assertTrue(screen_text.locate(self.scan, "工作群")["ambiguous"])

    def test_region_narrows_to_unique(self):
        m = screen_text.locate(self.scan, "工作群", region=(0, 0, 400, 800))
        self.assertTrue(m["found"])
        self.assertEqual(m["best"]["cx"], 40)
        self.assertEqual(m["votes"], 3)

    def test_exclude_removes_search_box_text(self):
        m = screen_text.locate(self.scan, "搜索", exclude=[(0, 0, 100, 100)])
        self.assertFalse(m["found"])

    def test_empty_scan_not_found(self):
        m = screen_text.locate({"bounds": (0, 0, 1, 1), "by_scale": {}}, "搜索")
        self.assertFalse(m["found"])
        self.assertIsNone(m["best"])


class RelativeRegionTests(unittest.TestCase):
    def test_top(self):
        self.assertEqual(screen_text.relative_region((10, 20, 1000, 500), "top"), (10, 20, 1000, 90))

    def test_left_top(self):
        self.assertEqual(screen_text.relative_region((10, 20, 1000, 500), "left-top"), (10, 20, 450, 150))

    def test_full_and_unknown(self):
        self.assertIsNone(screen_text.relative_region((0, 0, 10, 10), "full"))
        self.assertIsNone(screen_text.relative_region((0, 0, 10, 10), None))
        with self.assertRaises(screen_text.ScreenTextError):
            screen_text.relative_region((0, 0, 10, 10), "middle")

    def test_tiny_window_keeps_positive_size(self):
        self.assertEqual(screen_text.relative_region((0, 0, 10, 1), "top"), (0, 0, 10, 1))


class _FakeWord:
    def __init__(self, x, y, w, h):
        self.bounding_rect = type("Rect", (), {"x": x, "y": y, "width": w, "height": h})()


class _FakeLine:
    def __init__(self, text, words):
        self.text = text
        self.words = words


class _FakeResult:
    def __init__(self, lines):
        self.lines = lines


def _run_with_fake(result, engine):
    """用假的 WinRT 对象跑 _windows_lines_with_boxes：只验证「行外框 = 各词外框并集」。"""
    class Bitmap:
        pass

    class Decoder:
        @staticmethod
        async def create_async(stream):
            return Decoder()

        async def get_software_bitmap_async(self, *args):
            return Bitmap()

    class Writer:
        def __init__(self, stream):
            self.stream = stream

        def write_bytes(self, data):
            return len(data)

        async def store_async(self):
            return None

        async def flush_async(self):
            return None

        def detach_stream(self):
            return None

    class Stream:
        def seek(self, pos):
            return None

    import winsdk.windows.graphics.imaging as imaging
    import winsdk.windows.storage.streams as streams
    with mock.patch.object(imaging, "BitmapDecoder", Decoder), \
            mock.patch.object(streams, "DataWriter", Writer), \
            mock.patch.object(streams, "InMemoryRandomAccessStream", Stream), \
            mock.patch.object(ocr, "_windows_engine", lambda language=None: engine):
        return asyncio.run(ocr._windows_lines_with_boxes(b"png"))


class _CountingEngine:
    def __init__(self, result):
        self._result = result
        self.calls = 0

    async def recognize_async(self, bitmap):
        self.calls += 1
        return self._result


class RecognizeWithBoxesUnitTests(unittest.TestCase):
    def setUp(self):
        try:
            import winsdk  # noqa: F401
        except ImportError:
            self.skipTest("本机没有 winsdk")

    def test_box_is_union_of_words_and_blank_lines_dropped(self):
        result = _FakeResult([
            _FakeLine("文 件", [_FakeWord(10, 20, 30, 12), _FakeWord(45, 21, 28, 12)]),
            _FakeLine("   ", [_FakeWord(0, 0, 1, 1)]),
            _FakeLine("空", []),
        ])
        engine = _CountingEngine(result)
        self.assertEqual(_run_with_fake(result, engine), [{"text": "文 件", "box": [10, 20, 63, 13]}])
        self.assertEqual(engine.calls, 1)

    def test_engine_missing_raises(self):
        with self.assertRaisesRegex(ocr.OcrError, "没有可用语言包"):
            _run_with_fake(_FakeResult([]), None)

    def test_input_validation_and_backend(self):
        with self.assertRaisesRegex(ocr.OcrError, "为空"):
            ocr.recognize_with_boxes(b"")
        with self.assertRaisesRegex(ocr.OcrError, "无法解码"):
            ocr.recognize_with_boxes(b"not-an-image")
        buffer = io.BytesIO()
        from PIL import Image
        Image.new("RGB", (4, 4), (255, 255, 255)).save(buffer, format="PNG")
        # 引擎名不认识：如实报错，不悄悄回退成别的引擎。
        with self.assertRaisesRegex(ocr.OcrError, "不认识的识别引擎"):
            ocr.recognize_with_boxes(buffer.getvalue(), engine="tesseract")
        # 指定 windows 引擎但本机没有：如实报错，不悄悄换引擎。
        with mock.patch.object(ocr, "available", lambda: "tesseract"):
            with self.assertRaisesRegex(ocr.OcrError, "文字定位"):
                ocr.recognize_with_boxes(buffer.getvalue(), engine="windows")
        self.assertEqual(ocr.engine_of(None), ocr.DEFAULT_ENGINE)
        self.assertEqual(ocr.engine_of(" Windows "), ocr.engine_of("windows"))

class EngineSelectionTests(unittest.TestCase):
    """引擎选择：默认 rapid、不认识的如实报错、倍数表。"""

    def test_default_and_normalization(self):
        self.assertEqual(ocr.DEFAULT_ENGINE, "rapid")
        self.assertEqual(ocr.engine_of(None), "rapid")
        self.assertEqual(ocr.engine_of("Rapid"), "rapid")
        self.assertEqual(ocr.engine_of("WINDOWS"), "windows")

    def test_unknown_engine_raises(self):
        with self.assertRaisesRegex(ocr.OcrError, "不认识的识别引擎"):
            ocr.engine_of("paddle")

    def test_scales_table(self):
        self.assertEqual(ocr.engine_scales("rapid"), (1, 2))
        self.assertEqual(ocr.engine_scales("windows"), (2, 3, 4))
        self.assertEqual(ocr.engine_scales(None), ocr.engine_scales(ocr.DEFAULT_ENGINE))

    def test_rapid_missing_raises_clear_error(self):
        # _rapid_engine 全局有缓存：先清掉再让 import 失败，测完还原。
        saved = ocr._rapid_engine
        ocr._rapid_engine = None
        try:
            with mock.patch.dict("sys.modules", {"rapidocr_onnxruntime": None}):
                with self.assertRaisesRegex(ocr.OcrError, "rapidocr_onnxruntime"):
                    ocr._rapid_lines(_png_bytes())
        finally:
            ocr._rapid_engine = saved


def _png_bytes():
    import io as _io
    from PIL import Image as _Image
    buf = _io.BytesIO()
    _Image.new("RGB", (8, 8), (255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


class RecognizeWithBoxesRealTests(unittest.TestCase):
    """真库测试：winsdk 真识别一张合成图，核对行数与坐标。"""

    def setUp(self):
        try:
            import winsdk  # noqa: F401
            if ocr.available() != "windows":
                self.skipTest("本机没有 Windows 自带文字识别")
        except ImportError:
            self.skipTest("本机没有 winsdk")

    def test_real_recognition_returns_lines_and_boxes(self):
        from PIL import Image, ImageDraw, ImageFont
        font_path = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "msyh.ttc")
        if not os.path.exists(font_path):
            self.skipTest("没有微软雅黑字体")
        image = Image.new("RGB", (420, 120), (245, 245, 245))
        draw = ImageDraw.Draw(image)
        draw.text((60, 30), "文件传输助手", font=ImageFont.truetype(font_path, 30), fill=(20, 20, 20))
        big = image.resize((840, 240), Image.LANCZOS)
        buffer = io.BytesIO()
        big.save(buffer, format="PNG")
        result = ocr.recognize_with_boxes(buffer.getvalue(), engine="windows")
        self.assertEqual(result["engine"], "windows")
        self.assertEqual((result["width"], result["height"]), (840, 240))
        self.assertEqual(len(result["lines"]), 1)
        self.assertEqual(screen_text.normalize_text(result["lines"][0]["text"]), "文件传输助手")
        box = result["lines"][0]["box"]
        self.assertAlmostEqual(box[0], 120, delta=8)
        # 文字画在 y=30，字形顶部在基线之上约 3~8px（放大 2 倍后即 66~76）。
        self.assertGreaterEqual(box[1], 60)
        self.assertLessEqual(box[1], 80)
        self.assertGreaterEqual(box[3], 40)


class RapidRealEngineTests(unittest.TestCase):
    """真库测试：默认引擎 rapidocr 真识别一张合成图（真模型，非 mock）。"""

    def setUp(self):
        try:
            import rapidocr_onnxruntime  # noqa: F401
        except ImportError:
            self.skipTest("本机没有 rapidocr_onnxruntime")

    def test_default_engine_is_rapid_and_reads_text(self):
        from PIL import Image, ImageDraw, ImageFont
        font_path = os.path.join(os.environ.get("WINDIR", r"C://Windows"), "Fonts", "msyh.ttc")
        if not os.path.exists(font_path):
            self.skipTest("没有微软雅黑字体")
        image = Image.new("RGB", (420, 120), (245, 245, 245))
        draw = ImageDraw.Draw(image)
        draw.text((60, 30), "文件传输助手", font=ImageFont.truetype(font_path, 30), fill=(20, 20, 20))
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        result = ocr.recognize_with_boxes(buffer.getvalue())
        self.assertEqual(result["engine"], "rapid")
        self.assertEqual((result["width"], result["height"]), (420, 120))
        self.assertTrue(result["lines"])
        best = max(result["lines"], key=lambda line: screen_text.score_pair("文件传输助手", line["text"]))
        self.assertGreaterEqual(screen_text.score_pair("文件传输助手", best["text"]), 0.95)
        self.assertEqual(best["confidence"], max(line["confidence"] for line in result["lines"]))
        # 坐标应框住字形：画在 (60,30) 起、约 191px 宽。
        self.assertLessEqual(best["box"][0], 65)
        self.assertGreaterEqual(best["box"][2], 150)


class SourceAnchorTests(unittest.TestCase):
    """源码锚点：带坐标识别不得走会缩放/丢坐标的文档识别路径。"""

    def test_ocr_source_keeps_boxes(self):
        with open(os.path.join(ROOT, "app", "ocr.py"), encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("async def _windows_lines_with_boxes", source)
        self.assertIn("w.bounding_rect.x", source)
        self.assertIn("def recognizeize_with_boxes".replace("recognizeize", "recognize"), source)

    def test_screen_text_has_no_click_or_grab(self):
        with open(os.path.join(ROOT, "app", "screen_text.py"), encoding="utf-8") as handle:
            source = handle.read()
        self.assertNotIn("pywinauto.mouse", source)
        self.assertNotIn("ImageGrab", source)
        self.assertNotIn("SetForegroundWindow", source)


if __name__ == "__main__":
    unittest.main()
