"""ui_theme 的刻度必须自证：颜色达标、函数不悄悄改外观。

这一层不测"好不好看"——那是主观的。只测三条能被机器判死的事实：
1. 说明文字色在项目实际用到的每种底色上都要过 WCAG 正文门槛（4.5）。
2. ``font_css`` 只拼传进来的项，不补默认值（否则逐项迁移会悄悄改外观）。
3. ``apply_control_height`` 不覆盖已有的 min-height（各面板自定的高度不能被抹平）。
"""
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import ui_theme


def _qapp():
    """QApplication 必须是进程内单例，重复创建会让 Qt 直接 abort。"""
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    return app


# 项目里真实出现过的文字底色（不是随手编的）：
# 白底=弹窗，卡片底=#FAFAFA，面板底=#F1EFE8，浅紫底=#F7F7FF
BACKGROUNDS = ("#FFFFFF", "#FAFAFA", "#F1EFE8", "#F7F7FF")


def _relative_luminance(hex_color):
    text = str(hex_color).lstrip("#")
    channels = [int(text[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
    parts = [
        (c / 12.92) if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        for c in channels
    ]
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]


def contrast(fg, bg):
    a, b = _relative_luminance(fg), _relative_luminance(bg)
    high, low = max(a, b), min(a, b)
    return (high + 0.05) / (low + 0.05)


class ContrastTests(unittest.TestCase):
    """说明文字必须真的看得清，否则小字号压上去就是虚的。"""

    def test_muted_text_passes_on_every_real_background(self):
        for bg in BACKGROUNDS:
            ratio = contrast(ui_theme.TEXT_MUTED, bg)
            self.assertGreaterEqual(
                ratio, 4.5, "%s on %s 只有 %.2f" % (ui_theme.TEXT_MUTED, bg, ratio)
            )

    def test_secondary_text_passes_on_every_real_background(self):
        for bg in BACKGROUNDS:
            ratio = contrast(ui_theme.TEXT_SECONDARY, bg)
            self.assertGreaterEqual(
                ratio, 4.5,
                "%s on %s 只有 %.2f" % (ui_theme.TEXT_SECONDARY, bg, ratio),
            )

    def test_primary_text_is_stronger_than_secondary(self):
        primary = contrast(ui_theme.TEXT_PRIMARY, "#FFFFFF")
        secondary = contrast(ui_theme.TEXT_SECONDARY, "#FFFFFF")
        self.assertGreater(primary, secondary)

    def test_old_failing_grays_would_have_failed(self):
        """反证：被换掉的两个灰确实不达标，否则这次替换就是无意义改动。"""
        self.assertLess(contrast("#888780", "#F1EFE8"), 4.5)
        self.assertLess(contrast("#777777", "#F1EFE8"), 4.5)


class FontCssTests(unittest.TestCase):
    """font_css 是逐项迁移的工具，绝不能顺手补默认值。"""

    def test_empty_call_returns_empty_string(self):
        self.assertEqual(ui_theme.font_css(), "")

    def test_only_size(self):
        self.assertEqual(ui_theme.font_css(20), "font-size: 20px;")

    def test_only_weight(self):
        self.assertEqual(ui_theme.font_css(weight=600), "font-weight: 600;")

    def test_only_color(self):
        self.assertEqual(ui_theme.font_css(color="#5F5E5A"), "color: #5F5E5A;")

    def test_order_is_size_weight_color(self):
        css = ui_theme.font_css(20, 600, "#444441")
        self.assertEqual(css, "font-size: 20px;font-weight: 600;color: #444441;")

    def test_trailing_semicolon_always_present(self):
        for css in (
            ui_theme.font_css(9),
            ui_theme.font_css(weight=400),
            ui_theme.font_css(color="#000"),
        ):
            self.assertTrue(css.endswith(";"), css)

    def test_float_size_is_truncated_to_int(self):
        """9.9 这种值会让 Qt 解析出奇怪结果，统一取整。"""
        self.assertEqual(ui_theme.font_css(9.9), "font-size: 9px;")

    def test_title_css_matches_old_hardcoded_value(self):
        """视觉零变化：等价于原来手写的 "font-size: 20px; font-weight: 600;"。"""
        self.assertEqual(
            ui_theme.font_css(ui_theme.FONT_TITLE, ui_theme.WEIGHT_SEMI),
            "font-size: 20px;font-weight: 600;",
        )


class ControlHeightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _qapp()

    def test_css_pins_both_min_and_max(self):
        css = ui_theme.control_height_css()
        self.assertIn("min-height: %dpx" % ui_theme.CONTROL_HEIGHT, css)
        self.assertIn("max-height: %dpx" % ui_theme.CONTROL_HEIGHT, css)

    def test_default_height_is_twenty_two(self):
        """22 是实测里较大的那个值；改成更小的会让输入框文字贴边。"""
        self.assertEqual(ui_theme.CONTROL_HEIGHT, 22)

    def test_apply_returns_the_widgets(self):
        from PySide6.QtWidgets import QPushButton

        button = QPushButton("x")
        self.assertEqual(ui_theme.apply_control_height(button), (button,))

    def test_apply_sets_height_on_widget(self):
        from PySide6.QtWidgets import QPushButton

        button = QPushButton("x")
        ui_theme.apply_control_height(button)
        self.assertIn("min-height: 22px", button.styleSheet())

    def test_none_is_skipped_without_error(self):
        from PySide6.QtWidgets import QPushButton

        button = QPushButton("x")
        ui_theme.apply_control_height(None, button, None)
        self.assertIn("min-height: 22px", button.styleSheet())

    def test_existing_min_height_is_not_overwritten(self):
        """各面板自己定的高度不能被抹平，否则就是视觉改动。"""
        from PySide6.QtWidgets import QPushButton

        button = QPushButton("x")
        button.setStyleSheet("min-height: 34px;")
        ui_theme.apply_control_height(button)
        self.assertEqual(button.styleSheet(), "min-height: 34px;")

    def test_existing_style_is_preserved(self):
        from PySide6.QtWidgets import QPushButton

        button = QPushButton("x")
        button.setStyleSheet("color: red")
        ui_theme.apply_control_height(button)
        sheet = button.styleSheet()
        self.assertIn("color: red", sheet)
        self.assertIn("min-height: 22px", sheet)
        # 拼接不能出现 "redmin-height" 这类粘字
        self.assertNotIn("redmin-height", sheet)

    def test_style_ending_with_semicolon_not_doubled(self):
        from PySide6.QtWidgets import QPushButton

        button = QPushButton("x")
        button.setStyleSheet("color: red;")
        ui_theme.apply_control_height(button)
        self.assertNotIn(";;", button.styleSheet())


class PickFontFamilyTests(unittest.TestCase):
    """字体选择是纯函数，为了能在没有 GUI 的环境里测。"""

    def test_prefers_microsoft_yahei_ui(self):
        available = ["Segoe UI", "Microsoft YaHei", "Microsoft YaHei UI"]
        self.assertEqual(ui_theme.pick_font_family(available), "Microsoft YaHei UI")

    def test_falls_back_to_yahei_when_ui_variant_missing(self):
        self.assertEqual(
            ui_theme.pick_font_family(["Segoe UI", "Microsoft YaHei"]),
            "Microsoft YaHei",
        )

    def test_falls_back_to_pingfang(self):
        self.assertEqual(ui_theme.pick_font_family(["PingFang SC"]), "PingFang SC")

    def test_returns_empty_when_nothing_matches(self):
        """空串表示交给系统默认——不能瞎凑一个不存在的字体名。"""
        self.assertEqual(ui_theme.pick_font_family(["Segoe UI", "Arial"]), "")

    def test_handles_none(self):
        self.assertEqual(ui_theme.pick_font_family(None), "")

    def test_handles_empty(self):
        self.assertEqual(ui_theme.pick_font_family([]), "")

    def test_tolerates_non_string_items(self):
        """QFontDatabase 返回的是 str，但防御一下序列里的异物。"""
        self.assertEqual(
            ui_theme.pick_font_family([None, 123, "Microsoft YaHei UI"]),
            "Microsoft YaHei UI",
        )


class FontStackTests(unittest.TestCase):
    def test_stack_first_entry_is_yahei_ui(self):
        self.assertEqual(ui_theme.FONT_FAMILY_STACK[0], "Microsoft YaHei UI")

    def test_no_duplicates_in_stack(self):
        self.assertEqual(
            len(set(ui_theme.FONT_FAMILY_STACK)),
            len(ui_theme.FONT_FAMILY_STACK),
        )

    def test_all_entries_non_empty(self):
        for entry in ui_theme.FONT_FAMILY_STACK:
            self.assertTrue(entry.strip(), repr(entry))


class RadiusScaleTests(unittest.TestCase):
    """圆角收拢成三档；值必须来自现有代码，不能新造。"""

    def test_three_tiers_are_ordered(self):
        self.assertLess(ui_theme.RADIUS_SMALL, ui_theme.RADIUS_MEDIUM)
        self.assertLess(ui_theme.RADIUS_MEDIUM, ui_theme.RADIUS_LARGE)

    def test_small_is_four(self):
        self.assertEqual(ui_theme.RADIUS_SMALL, 4)

    def test_medium_is_six(self):
        self.assertEqual(ui_theme.RADIUS_MEDIUM, 6)

    def test_large_is_ten(self):
        self.assertEqual(ui_theme.RADIUS_LARGE, 10)


class NoNewValuesTests(unittest.TestCase):
    """本轮约定「视觉零变化」：不能借着收拢刻度的名头引入新字号。"""

    def test_only_three_font_sizes(self):
        sizes = {ui_theme.FONT_TITLE, ui_theme.FONT_BODY, ui_theme.FONT_SMALL}
        self.assertEqual(sizes, {20, 9, 8})

    def test_body_size_unchanged(self):
        self.assertEqual(ui_theme.FONT_BODY, 9)

    def test_semi_weight_is_six_hundred(self):
        self.assertEqual(ui_theme.WEIGHT_SEMI, 600)

    def test_weight_ladder_is_ordered(self):
        self.assertLess(ui_theme.WEIGHT_NORMAL, ui_theme.WEIGHT_MEDIUM)
        self.assertLess(ui_theme.WEIGHT_MEDIUM, ui_theme.WEIGHT_SEMI)
        self.assertLess(ui_theme.WEIGHT_SEMI, ui_theme.WEIGHT_BOLD)
