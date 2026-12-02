"""对比度计算与候选色挑选（WCAG 2.1）。

改配色不能凭感觉：「这个灰看着还行」在小字号浅底上往往是看不清的。
WCAG 门槛：正文 ≥4.5，大字号（≥18pt/14pt bold）≥3.0。
"""
import sys


def _channel(value):
    value = value / 255.0
    return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4


def luminance(hex_color):
    text = str(hex_color or "").lstrip("#")
    if len(text) != 6:
        raise ValueError(f"不是 6 位十六进制颜色: {hex_color!r}")
    r, g, b = (int(text[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def contrast(fg, bg):
    a, b = luminance(fg), luminance(bg)
    hi, lo = max(a, b), min(a, b)
    return round((hi + 0.05) / (lo + 0.05), 2)


BACKGROUNDS = {
    "白底": "#FFFFFF",
    "卡片底": "#FAFAFA",
    "面板底": "#F1EFE8",
    "浅紫底": "#F7F7FF",
}

CANDIDATES = [
    "#888780",  # 现用（卡片提示）
    "#777777",  # 现用（subtitle）
    "#6B6A78",
    "#666666",
    "#5F5E5A",
    "#5A5964",
    "#4A4956",
]


def main():
    print("当前在用的小字颜色：")
    for color in ("#888780", "#777777"):
        print(f"  {color}")
        for label, bg in BACKGROUNDS.items():
            ratio = contrast(color, bg)
            mark = "OK " if ratio >= 4.5 else "低!"
            print(f"     vs {label:<6} {bg}  {ratio:>5}  {mark}")

    print("\n候选替换色（要≥4.5 才算达标）：")
    header = "  颜色      " + "  ".join(f"{label:<7}" for label in BACKGROUNDS)
    print(header)
    for color in CANDIDATES:
        cells = []
        for label, bg in BACKGROUNDS.items():
            ratio = contrast(color, bg)
            cells.append(f"{ratio:>4}{'✓' if ratio >= 4.5 else '✗':<3}")
        print(f"  {color}  " + "  ".join(cells))
    return 0


if __name__ == "__main__":
    sys.exit(main())
