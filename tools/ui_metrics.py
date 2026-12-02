"""UI 度量探针：把"看着不对"变成可核对的数字。

量三件靠肉眼容易看错、但确实影响观感的事：

1. **同行错位**：按钮 20px、输入框 22px，同一行基线和高度不一致 → 看着歪。
2. **层次缺失**：标题 20px 之后，副标题/小节标题/正文/按钮全是 9pt，
   没有任何中间层次 → 看着平、抓不到重点。
3. **对比度不足**：浅灰小字压在浅底上，可读性差。
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QComboBox, QLabel, QLineEdit, QPushButton, QWidget,
)

INTERACTIVE = (QPushButton, QLineEdit, QComboBox)


def _lum(hex_color):
    """WCAG 相对亮度。"""
    text = str(hex_color or "").lstrip("#")
    if len(text) != 6:
        return None
    try:
        channels = [int(text[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
    except ValueError:
        return None
    parts = [(c / 12.92) if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
             for c in channels]
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]


def contrast(fg, bg="#FFFFFF"):
    """WCAG 对比度比值；4.5 是正文的门槛，3.0 是大字门槛。"""
    a, b = _lum(fg), _lum(bg)
    if a is None or b is None:
        return None
    hi, lo = max(a, b), min(a, b)
    return round((hi + 0.05) / (lo + 0.05), 2)


def collect_rows(panel):
    rows = []
    for child in panel.findChildren(QWidget):
        if not child.isVisible() or child.width() <= 1 or child.height() <= 1:
            continue
        font = child.font()
        rows.append({
            "cls": type(child).__name__,
            "widget": child,
            "h": child.geometry().height(),
            "y": child.geometry().y(),
            "fs": font.pointSizeF() if font.pointSizeF() > 0 else font.pixelSize(),
            "bold": font.weight() >= 600,
            "text": (child.text()[:18] if hasattr(child, "text") else ""),
        })
    return rows


def report(name, panel):
    rows = collect_rows(panel)
    print(f"\n{'=' * 72}\n{name}\n{'=' * 72}")

    # --- 1. 同行错位：按 y 聚类，同簇内交互控件高度不一致就是错位 ---
    interactive = [r for r in rows if isinstance(r["widget"], INTERACTIVE)]
    by_y = {}
    for row in interactive:
        key = round(row["y"] / 6)     # 6px 容差聚成同一行
        by_y.setdefault(key, []).append(row)

    misaligned = []
    for group in by_y.values():
        heights = {row["h"] for row in group}
        if len(heights) > 1:
            misaligned.append(group)
    if misaligned:
        print(f"[错位] {len(misaligned)} 行里交互控件高度不一致：")
        for group in misaligned:
            detail = "  ".join(f"{r['text'] or r['cls']}={r['h']}px" for r in group)
            print(f"   y≈{group[0]['y']}: {detail}")
    else:
        print("[对齐] 同一行交互控件高度一致")

    # --- 2. 层次：字号分布 ---
    from collections import Counter
    sizes = Counter(r["fs"] for r in rows if r["fs"])
    print(f"[字号] {dict(sizes.most_common())}")
    body_size = max(sizes, key=sizes.get) if sizes else 0
    body_share = sizes.get(body_size, 0) / max(1, sum(sizes.values()))
    if body_share > 0.8:
        print(f"   ! {body_share:.0%} 的控件都挤在同一个字号（{body_size}）——层次扁平")

    # --- 3. 对比度 ---
    grays = []
    for row in rows:
        sheet = row["widget"].styleSheet() or ""
        if "color:" in sheet and "#" in sheet:
            import re
            found = re.search(r"(?<!background-)\bcolor:\s*(#[0-9A-Fa-f]{6})", sheet)
            if found:
                grays.append((found.group(1), row["text"] or row["cls"]))
    if grays:
        print("[对比度] 文字色 vs 白底（正文门槛 4.5）:")
        for color, label in grays:
            ratio = contrast(color, "#FFFFFF")
            flag = "  " if ratio is None or ratio >= 4.5 else " !"
            print(f"   {flag}{color}  {ratio}  {label[:30]}")


def main():
    app = QApplication.instance() or QApplication([])
    from app import config as cfg

    conf = cfg.load()

    class FakeChat:
        config = conf
        memory = None

        def append_status(self, *_a, **_k):
            pass

    factories = [
        ("记忆面板", "app.memory_panel", "MemoryPanel"),
        ("审计面板", "app.audit_panel", "AuditPanel"),
        ("项目面板", "app.project_panel", "ProjectPanel"),
    ]
    for label, module_name, cls_name in factories:
        try:
            module = __import__(module_name, fromlist=[cls_name])
            panel = getattr(module, cls_name)(FakeChat())
            panel.show()
            app.processEvents()
            report(label, panel)
            panel.hide()
        except Exception as exc:  # noqa: BLE001
            print(f"[跳过] {label}: {type(exc).__name__}: {exc}")

    print(f"\n{'=' * 72}")
    print("参考：常用灰阶在白底上的对比度")
    for color in ("#777777", "#888780", "#8A6D3B", "#5F5E5A", "#444441", "#666666"):
        print(f"   {color}  {contrast(color, '#FFFFFF')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
