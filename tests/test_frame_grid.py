# -*- coding: utf-8 -*-
"""v1.0.34 S2：256×160 采样网格变化检测（纯 PIL，不新增依赖）。

判据：
1. 同图网格相等 → changed=False；文字级小区域变化可检出并给出包围框；
2. rect 按 size 映射回原图坐标（不给 size 则是网格坐标）；
3. 阈值边界严格大于；输入缺失/长度不符/阈值非法返回 None（不猜）；
4. 旧的 frames_identical / changed_ratio / compare_frames 契约不变。
"""
import base64
import io
import time
import unittest

from PIL import Image, ImageDraw

from app import frame_stability


def _data_url(image):
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _white(width=1000, height=600):
    return Image.new("RGB", (width, height), (255, 255, 255))


class LumaGridTests(unittest.TestCase):
    def test_identical_images_have_equal_grids(self):
        image = _white()
        before = frame_stability.luma_grid(_data_url(image))
        after = frame_stability.luma_grid(_data_url(image.copy()))
        self.assertIsNotNone(before)
        self.assertEqual(len(before), frame_stability.GRID_COLS * frame_stability.GRID_ROWS)
        self.assertEqual(before, after)
        self.assertEqual(frame_stability.compare_grid(before, after),
                         {"changed": False, "rect": None})

    def test_text_sized_small_change_is_detected(self):
        image = _white()
        changed = image.copy()
        ImageDraw.Draw(changed).text((820, 500), "A", fill=(0, 0, 0))
        before = frame_stability.luma_grid(_data_url(image))
        after = frame_stability.luma_grid(_data_url(changed))
        result = frame_stability.compare_grid(before, after, size=(1000, 600))
        self.assertTrue(result["changed"])
        rect = result["rect"]
        self.assertEqual(len(rect), 4)
        # 变化框应落在文字附近，而不是整幅图
        self.assertLessEqual(rect[0], 840)
        self.assertGreaterEqual(rect[0] + rect[2], 800)
        self.assertLessEqual(rect[1], 520)
        self.assertGreaterEqual(rect[1] + rect[3], 490)
        self.assertLess(rect[2], 200)
        self.assertLess(rect[3], 100)

    def test_rect_maps_back_to_original_coordinates(self):
        image = _white()
        changed = image.copy()
        ImageDraw.Draw(changed).rectangle((980, 580, 984, 584), fill=(0, 0, 0))
        before = frame_stability.luma_grid(_data_url(image))
        after = frame_stability.luma_grid(_data_url(changed))
        grid_result = frame_stability.compare_grid(before, after)
        self.assertTrue(grid_result["changed"])
        grid_rect = grid_result["rect"]
        self.assertLessEqual(grid_rect[0] + grid_rect[2], frame_stability.GRID_COLS)
        self.assertLessEqual(grid_rect[1] + grid_rect[3], frame_stability.GRID_ROWS)
        mapped = frame_stability.compare_grid(before, after, size=(2000, 1000))["rect"]
        self.assertGreater(mapped[0], 1500)
        self.assertGreater(mapped[1], 700)

    def test_threshold_boundary_is_strictly_greater(self):
        size = frame_stability.GRID_COLS * frame_stability.GRID_ROWS
        before = bytes(size)
        at_boundary = bytearray(size)
        at_boundary[0] = frame_stability.GRID_THRESHOLD
        self.assertEqual(
            frame_stability.compare_grid(before, bytes(at_boundary)),
            {"changed": False, "rect": None},
        )
        over = bytearray(size)
        over[12345] = frame_stability.GRID_THRESHOLD + 1
        result = frame_stability.compare_grid(before, bytes(over))
        self.assertTrue(result["changed"])
        self.assertEqual(len(result["rect"]), 4)

    def test_invalid_inputs_return_none_not_guess(self):
        grid = bytes(frame_stability.GRID_COLS * frame_stability.GRID_ROWS)
        self.assertIsNone(frame_stability.luma_grid(None))
        self.assertIsNone(frame_stability.luma_grid(""))
        self.assertIsNone(frame_stability.luma_grid("data:image/png;base64,@@@"))
        self.assertIsNone(frame_stability.luma_grid("not-a-data-url"))
        self.assertIsNone(frame_stability.compare_grid(None, grid))
        self.assertIsNone(frame_stability.compare_grid(grid, None))
        self.assertIsNone(frame_stability.compare_grid(b"short", grid))
        self.assertIsNone(frame_stability.compare_grid(grid, grid, threshold="bad"))

    def test_compare_grid_is_fast(self):
        size = frame_stability.GRID_COLS * frame_stability.GRID_ROWS
        before = bytes(size)
        after = bytearray(size)
        after[0] = 200
        after[-1] = 200
        start = time.perf_counter()
        for _ in range(20):
            frame_stability.compare_grid(before, bytes(after), threshold=6)
        elapsed_ms = (time.perf_counter() - start) * 1000.0 / 20.0
        self.assertLess(elapsed_ms, 30.0, "单次网格对比应很快，实测 %.2fms" % elapsed_ms)


class LegacyContractTests(unittest.TestCase):
    def test_compare_frames_contract_unchanged(self):
        image = _white(200, 200)
        changed = image.copy()
        ImageDraw.Draw(changed).rectangle((0, 0, 20, 20), fill=(255, 0, 0))
        before, after = _data_url(image), _data_url(changed)
        self.assertTrue(frame_stability.frames_identical(before, before))
        self.assertFalse(frame_stability.frames_identical(before, after))
        same = frame_stability.compare_frames(before, before)
        self.assertEqual(same["known"], True)
        self.assertEqual(same["screen_changed"], False)
        self.assertEqual(same["changed_ratio"], 0.0)
        diff = frame_stability.compare_frames(before, after)
        self.assertTrue(diff["known"])
        self.assertTrue(diff["screen_changed"])
        self.assertGreater(diff["changed_ratio"], 0.0)


if __name__ == "__main__":
    unittest.main()
