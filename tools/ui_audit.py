"""UI 一致性审计：把散落各处的字号/字重/颜色/间距统计出来。

为什么需要它：项目有 54 处 setStyleSheet、10 个面板各自手写样式，没有统一的
设计 token。靠肉眼翻代码看不出「同一个次要文字用了 6 种灰」这种事，先量化。
"""
import collections
import glob
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = sorted(glob.glob(os.path.join(ROOT, "app", "*.py"))) + [os.path.join(ROOT, "main.py")]

PATTERNS = {
    "font-size": re.compile(r"font-size:\s*(\d+)px"),
    "font-weight": re.compile(r"font-weight:\s*(\d+)"),
    "color": re.compile(r"(?<!background-)\bcolor:\s*(#[0-9A-Fa-f]{6})"),
    "background": re.compile(r"background(?:-color)?:\s*(#[0-9A-Fa-f]{6})"),
    "border-radius": re.compile(r"border-radius:\s*(\d+)px"),
    "padding": re.compile(r"padding:\s*([0-9]+px(?:\s+[0-9]+px)*)"),
    "margin": re.compile(r"margin[^:]*:\s*([0-9]+px(?:\s+[0-9]+px)*)"),
}


def main():
    counters = {key: collections.Counter() for key in PATTERNS}
    per_file = collections.defaultdict(lambda: collections.Counter())

    for path in FILES:
        try:
            text = open(path, encoding="utf-8").read()
        except OSError:
            continue
        name = os.path.basename(path)
        for key, pattern in PATTERNS.items():
            for hit in pattern.findall(text):
                value = hit.upper() if key in ("color", "background") else hit
                counters[key][value] += 1
                per_file[name][key] += 1

    for key in ("font-size", "font-weight", "border-radius"):
        items = counters[key]
        print(f"\n=== {key}（{len(items)} 种取值 / 共 {sum(items.values())} 次）===")
        for value, count in items.most_common():
            print(f"  {value:>10}px  ×{count}" if key != "font-weight" else f"  {value:>10}     ×{count}")

    for key in ("color", "background"):
        items = counters[key]
        print(f"\n=== {key}（{len(items)} 种取值 / 共 {sum(items.values())} 次）===")
        for value, count in items.most_common():
            print(f"  {value}  ×{count}")

    print("\n=== padding / margin 写法（是否统一）===")
    for key in ("padding", "margin"):
        items = counters[key]
        print(f"  {key}: {len(items)} 种写法 / 共 {sum(items.values())} 次")
        for value, count in items.most_common(8):
            print(f"    {value!r} ×{count}")

    print("\n=== 各面板样式密度（哪个面板最“各写各的”）===")
    for name, counts in sorted(per_file.items(), key=lambda kv: -sum(kv[1].values())):
        total = sum(counts.values())
        if total:
            print(f"  {name:<26} 共 {total:>3} 处  " + " ".join(
                f"{k}={v}" for k, v in counts.most_common()))

    print("\n=== 结论提示 ===")
    for key in ("font-size", "font-weight", "color"):
        n = len(counters[key])
        if n > 4:
            print(f"  ! {key} 有 {n} 种取值——没有统一刻度，层次容易乱")


if __name__ == "__main__":
    main()
