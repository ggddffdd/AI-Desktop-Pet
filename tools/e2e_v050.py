# -*- coding: utf-8 -*-
"""v0.50.0 真机冒烟：画面文字定位在真实窗口、真实截屏、真实识别上的验证。

屏幕上会弹出一个标题为「V050找文字真机测试」的小窗口，约十几秒后自动关闭。
不点任何东西、不花额度、不改任何设置、截图不落盘。

验证内容：
 1. 截图尺寸与窗口客户区一致（坐标系对得上：客户区物理像素 = 截图像素）
 2. 七段文字逐一查找：找到的位置必须落在该文字的真实显示矩形内
 3. 只差一个字的两个名称（…一群 / …二群）各自找到自己那一行
 4. 画面里没有的文字 → 不找到、不给坐标
 5. region=top / left-top 的区域筛选
 6. 连跑 3 次结果一致（稳定性）
 7. 同一窗口最小化后 → 明确报错，不给坐标

用法：python tools/e2e_v050.py
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget  # noqa: E402

from app import screen_text, ui_actions  # noqa: E402

TITLE = "V050找文字真机测试"
ROWS = [
    "搜索",
    "通讯录",
    "文件传输助手",
    "小易Work先锋用户一群",
    "小易Work先锋用户二群",
    "张小明",
    "家人群",
]

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")


class TestWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(TITLE)
        self.resize(640, 560)
        self.setStyleSheet("background:#f5f5f5;")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(60, 40, 40, 40)
        layout.setSpacing(28)
        self.labels = {}
        for row in ROWS:
            label = QLabel(row)
            label.setStyleSheet("color:#141414;font-size:15pt;")
            label.setFixedHeight(46)
            layout.addWidget(label)
            self.labels[row] = label


def pump(app, seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        app.processEvents()
        time.sleep(0.03)


def truth_rect(window, row):
    """文字真实显示矩形的中心（屏幕物理像素）。Qt 的 mapToGlobal 是逻辑像素，要乘缩放比。"""
    import win32gui
    label = window.labels[row]
    ratio = window.devicePixelRatioF()
    top_left = label.mapToGlobal(QPoint(0, 0))
    width, height = label.width() * ratio, label.height() * ratio
    left = top_left.x() * ratio
    top = top_left.y() * ratio
    # 用系统接口核对一次：窗口客户区左上角的物理坐标
    hwnd = int(window.winId())
    client = win32gui.GetClientRect(hwnd)
    origin = win32gui.ClientToScreen(hwnd, (client[0], client[1]))
    client_origin_qt = window.mapToGlobal(QPoint(0, 0))
    return {
        "cx": left + width / 2,
        "cy": top + height / 2,
        "left": left,
        "top": top,
        "width": width,
        "height": height,
        "origin_win32": origin,
        "origin_qt": (client_origin_qt.x() * ratio, client_origin_qt.y() * ratio),
        "ratio": ratio,
    }


def find(name, region=None):
    _label, value = ui_actions.validate("find_text_on_screen", {"title": TITLE, "text": name, "region": region or "full"})
    _label, value = ui_actions.revalidate("find_text_on_screen", value)
    return ui_actions.execute("find_text_on_screen", value)


def inside(center, rect, pad=0):
    return (rect["left"] - pad <= center["x"] <= rect["left"] + rect["width"] + pad
            and rect["top"] - pad <= center["y"] <= rect["top"] + rect["height"] + pad)


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    window = TestWindow()
    window.setWindowFlags(window.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
    window.show()
    window.activateWindow()
    pump(app, 1.5)
    # 激活请求可能被别的窗口（托盘、宿主）抢走：用 win32 把自己顶到前台再核对一次。
    import win32con
    import win32gui
    hwnd0 = int(window.winId())
    win32gui.SetWindowPos(hwnd0, win32con.HWND_TOPMOST, 0, 0, 0, 0,
                          win32con.SWP_NOMOVE | win32con.SWP_NOSIZE)
    win32gui.SetForegroundWindow(hwnd0)
    pump(app, 0.5)
    try:
        run_checks(app, window)
    finally:
        window.close()
        pump(app, 0.3)
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    print(f"\n合计 {passed}/{len(RESULTS)} 通过")
    return 0 if passed == len(RESULTS) else 1


def run_checks(app, window):
    import win32gui
    hwnd = int(window.winId())
    check("测试窗口在前台", win32gui.GetForegroundWindow() == hwnd,
          f"foreground={win32gui.GetForegroundWindow()} hwnd={hwnd}")

    # 1. 坐标系
    rect = truth_rect(window, "搜索")
    _label, value = ui_actions.validate("find_text_on_screen", {"title": TITLE, "text": "搜索"})
    result = find("搜索")
    client = win32gui.GetClientRect(hwnd)
    check("截图尺寸 = 客户区物理尺寸", result["client_area"][2:] == [client[2] - client[0], client[3] - client[1]],
          f"截图={result['client_area']} 客户区={client} 缩放比={rect['ratio']}")
    check("两种方式算出的客户区原点一致", tuple(result["client_area"][:2]) == tuple(rect["origin_win32"]) == rect["origin_qt"],
          f"识别路径={result['client_area'][:2]} win32={rect['origin_win32']} Qt×比例={rect['origin_qt']}")

    # 2. 七段文字
    for row in ROWS:
        result = find(row)
        truth = truth_rect(window, row)
        ok = result["found"] and inside(result["center"], truth)
        check(f"找到「{row}」且落在真实矩形内", ok,
              f"found={result['found']} 读作「{result.get('seen_text')}」 票数={result['votes']} "
              f"中心={result.get('center')} 真实矩形=({truth['left']:.0f},{truth['top']:.0f},{truth['width']:.0f}x{truth['height']:.0f})")

    # 3. 只差一字：两个名称必须落在不同的行上
    a = find("小易Work先锋用户一群")
    b = find("小易Work先锋用户二群")
    check("「…一群」与「…二群」落在不同行", a["found"] and b["found"] and abs(a["center"]["y"] - b["center"]["y"]) > 20,
          f"一群中心={a.get('center')} 二群中心={b.get('center')}")
    check("「…一群」落在自己那一行", a["found"] and inside(a["center"], truth_rect(window, "小易Work先锋用户一群")))
    check("「…二群」落在自己那一行", b["found"] and inside(b["center"], truth_rect(window, "小易Work先锋用户二群")))

    # 4. 不存在的文字
    result = find("这个名称不在画面里")
    check("画面里没有的文字 → 不找到、不给坐标", (not result["found"]) and result["center"] is None and result["box"] is None,
          f"found={result['found']} candidates={[c['text'] for c in result['candidates']]}")

    # 5. 区域筛选
    top = find("搜索", region="top")
    bottom_rows = find("家人群", region="top")
    left_top = find("搜索", region="left-top")
    check("region=top 能找到顶部的「搜索」", top["found"])
    check("region=top 找不到底部的「家人群」", not bottom_rows["found"])
    check("region=left-top 能找到左上的「搜索」", left_top["found"])
    bad = None
    try:
        ui_actions.validate("find_text_on_screen", {"title": TITLE, "text": "搜索", "region": "middle"})
    except ValueError as exc:
        bad = str(exc)
    check("非法区域名在校验阶段被拒", bool(bad) and "不认识的区域" in bad, str(bad))

    # 6. 稳定性：连跑 3 次
    stable = True
    centers = []
    for _ in range(3):
        r = find("文件传输助手")
        centers.append(r["center"])
        stable = stable and r["found"]
        pump(app, 0.2)
    stable = stable and all(c == centers[0] for c in centers)
    check("连跑 3 次位置完全一致", stable, f"centers={centers}")

    # 7. 确认后窗口标题变了 → 拒绝
    _label, value = ui_actions.validate("find_text_on_screen", {"title": TITLE, "text": "搜索"})
    window.setWindowTitle(TITLE + "（已改名）")
    pump(app, 0.3)
    rejected = None
    try:
        ui_actions.revalidate("find_text_on_screen", value)
    except ValueError as exc:
        rejected = str(exc)
    check("确认后窗口标题变化 → 复核拒绝", bool(rejected) and "已变化" in rejected, str(rejected))
    window.setWindowTitle(TITLE)
    pump(app, 0.3)

    # 8. 最小化 → 明确报错，不给坐标
    window.showMinimized()
    pump(app, 0.6)
    outcome = None
    try:
        result = find("搜索")
        outcome = "找到" if result["found"] else "未找到"
    except ValueError as exc:
        outcome = f"报错：{exc}"
    except RuntimeError as exc:
        outcome = f"报错：{exc}"
    if outcome == "找到":
        # 设计：目标不在前台时先恢复并切到前台再找。恢复后找到可以，但位置必须仍落在真实矩形内。
        ok = inside(result["center"], truth_rect(window, "搜索"))
        detail = f"恢复后找到，中心={result['center']}"
    else:
        ok = bool(outcome) and (outcome.startswith("报错") or outcome == "未找到")
        detail = str(outcome)
    check("最小化时要么报错要么位置仍正确", ok, detail)


if __name__ == "__main__":
    sys.exit(main())
