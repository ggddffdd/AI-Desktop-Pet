"""卡片面板：桌宠点开后的"电脑管家"能力入口。

参考马维斯的卡片式布局，但用我们自己的安全闸门：
- 绿区卡片（只读）：点击直接带上预填话术进对话
- 黄区卡片（维护动作）：预填话术里强制带"先说明影响、等我确认"
- 红区操作不出现在面板上

数据来自 environment.card_snapshot()，一次采齐，不卡界面。
"""
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QFrame, QPushButton
)

from . import environment as env
from . import ui_theme

# 卡片定义：(图标, 标题, 描述, 预填话术, 区域)
# 区域 green=只读直接问 / amber=维护动作需确认
CARDS = [
    ("🩺", "系统体检", "CPU·内存·磁盘·开机项一次看全",
     "帮我做一次系统体检，把 CPU、内存、磁盘、开机启动项的情况告诉我，有问题的地方给出建议", "green"),
    ("📊", "谁在吃资源", "找出占用 CPU 最高的程序",
     "帮我查一下现在哪些程序最占 CPU，列出来并说明能不能关", "green"),
    ("💾", "磁盘空间", "看看各盘还剩多少",
     "帮我看看各个磁盘还剩多少空间，哪些盘快满了，给出清理建议", "green"),
    ("🌐", "网络状态", "网卡与流量概况",
     "帮我看看当前的网络状态和流量情况", "green"),
    ("🚀", "开机自启", "有哪些程序开机自己跑",
     "请读取本机真实的开机启动项，按来源列出名称；只分析可能影响，不要修改任何启动项", "green"),
    ("🧹", "清理垃圾", "扫描 7 天前的用户临时文件；确认后才清理",
     "先扫描当前用户临时目录中超过 7 天的普通文件，只告诉我数量、占用和扫描范围，不要删除；我看过结果后会单独决定是否清理", "amber"),
    ("⚙️", "系统设置", "改设置前先说清影响（需确认）",
     "我想调整一个 Windows 设置。先问我具体是哪项，说明作用和影响；只有我明确让你打开对应设置页面时才打开。不要替我修改设置", "amber"),
    ("🔧", "故障排查", "卡顿/崩溃/耗电 定位原因",
     "我的电脑最近有点问题，帮我排查一下原因，先只做检测不要改动任何设置", "green"),
]


class DataWorker(QThread):
    """后台采样系统数据，避免 0.5 秒采样卡住面板动画。"""
    done = Signal(dict)

    def __init__(self, with_top=False, parent=None):
        super().__init__(parent)
        self.with_top = with_top

    def run(self):
        try:
            self.done.emit(env.card_snapshot(with_top=self.with_top))
        except Exception:
            self.done.emit({})


class Card(QFrame):
    """一张能力卡片，点击发出预填话术。"""

    def __init__(self, icon, title, desc, prompt, zone, parent=None):
        super().__init__(parent)
        self.prompt = prompt
        self.zone = zone
        self.setObjectName("card")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(84)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(3)

        head = QHBoxLayout()
        icon_lbl = QLabel(icon)
        icon_lbl.setStyleSheet("font-size:20px;")
        title_lbl = QLabel(title)
        title_lbl.setStyleSheet(
            "font-size:13px; font-weight:500; color:%s;" %
            ("#854F0B" if zone == "amber" else "#26215C")
        )
        head.addWidget(icon_lbl)
        head.addWidget(title_lbl)
        head.addStretch(1)
        lay.addLayout(head)

        desc_lbl = QLabel(desc)
        desc_lbl.setWordWrap(True)
        desc_lbl.setStyleSheet("font-size:11px; color:%s;" % ui_theme.TEXT_SECONDARY)
        lay.addWidget(desc_lbl)

        self._apply_style()

    def _apply_style(self, hover=False):
        if self.zone == "amber":
            bg = "#FAC775" if hover else "#FAEEDA"
            border = "#854F0B"
        else:
            bg = "#CECBF6" if hover else "#EEEDFE"
            border = "#534AB7"
        self.setStyleSheet(
            "QFrame#card{background:%s; border:1px solid %s; border-radius:10px;}" %
            (bg, border)
        )

    def enterEvent(self, event):
        self._apply_style(hover=True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._apply_style(hover=False)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        self.window().on_card_clicked(self.prompt)


class CardPanel(QWidget):
    """桌宠点开后弹出的卡片面板。"""
    card_clicked = Signal(str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("小伴 · 电脑管家")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(600, 560)
        self._drag_pos = None
        self.data = {}
        self.data_worker = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self.frame = QFrame()
        self.frame.setObjectName("panelFrame")
        self.frame.setStyleSheet(
            "QFrame#panelFrame{background:#FFFFFF; border:1px solid #D3D1C7; border-radius:16px;}"
        )
        outer.addWidget(self.frame)

        lay = QVBoxLayout(self.frame)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)

        # 顶部：标题 + 关闭按钮
        top = QHBoxLayout()
        title_box = QVBoxLayout()
        title = QLabel("电脑管家")
        title.setStyleSheet("font-size:16px; font-weight:500; color:#26215C;")
        sub = QLabel("只读感知与系统维护；亲自干活交给点名的 Agent")
        sub.setStyleSheet("font-size:11px; color:%s;" % ui_theme.TEXT_SECONDARY)
        title_box.addWidget(title)
        title_box.addWidget(sub)
        top.addLayout(title_box, 1)

        close_btn = QPushButton("×")
        close_btn.setFixedSize(28, 28)
        close_btn.setStyleSheet(
            "QPushButton{border:none; border-radius:14px; background:#F1EFE8; "
            "font-size:18px; color:%s;}" % ui_theme.TEXT_SECONDARY
            + "QPushButton:hover{background:#D3D1C7;}"
        )
        close_btn.clicked.connect(self.hide)
        top.addWidget(close_btn)
        lay.addLayout(top)

        # 实时数据条
        self.data_label = QLabel("正在读取系统状态…")
        self.data_label.setWordWrap(True)
        self.data_label.setStyleSheet(
            "background:#F1EFE8; border-radius:8px; padding:8px; "
            "font-size:11px; color:%s;" % ui_theme.TEXT_PRIMARY
        )
        lay.addWidget(self.data_label)

        # 卡片网格
        grid = QGridLayout()
        grid.setSpacing(10)
        for i, (icon, name, desc, prompt, zone) in enumerate(CARDS):
            card = Card(icon, name, desc, prompt, zone, self)
            grid.addWidget(card, i // 2, i % 2)
        lay.addLayout(grid, 1)

        # 底部提示
        tip = QLabel("点卡片只预填需求，仍需你发送 · 黄色维护动作先说明影响、等确认")
        # 原本 #888780 在白底只有 3.61 对比度，10px 小字明显发虚
        tip.setStyleSheet("font-size:10px; color:%s;" % ui_theme.TEXT_MUTED)
        lay.addWidget(tip)

    # ---------- 数据刷新 ----------
    def refresh_data(self, with_top=False):
        """后台采样系统数据。with_top 只在系统体检时开（慢）。

        旧 worker 用完必须回收：QThread 只能 start 一次，且信号不重复连接，
        否则反复开关面板会累积线程对象和回调。
        """
        if self.data_worker is not None:
            if self.data_worker.isRunning():
                return
            try:
                self.data_worker.done.disconnect(self._on_data)
            except (TypeError, RuntimeError):
                pass
            self.data_worker.deleteLater()
            self.data_worker = None
        self.data_worker = DataWorker(with_top=with_top, parent=self)
        self.data_worker.done.connect(self._on_data)
        self.data_worker.start()

    def _on_data(self, data):
        self.data = data
        if not data:
            self.data_label.setText("系统数据读取失败（不影响对话）")
            return
        parts = []
        if data.get("cpu") is not None:
            core = f"/{data['cores']}核" if data.get("cores") else ""
            parts.append(f"CPU {data['cpu']}%{core}")
        if data.get("mem"):
            m = data["mem"]
            parts.append(f"内存 {m['percent']}%（{m['used_gb']}/{m['total_gb']}GB）")
        if data.get("disks"):
            c = next((d for d in data["disks"] if d[0].startswith("C")), None)
            if c:
                parts.append(f"C盘 剩{round(c[3] - c[2], 1)}GB")
        if data.get("processes") is not None:
            parts.append(f"{data['processes']}个进程")
        if data.get("startup") is not None:
            parts.append(f"{data['startup']}个启动项")
        network = data.get("network") or {}
        if network:
            parts.append(f"网络 ↓{network.get('download_kb_per_s', 0)} ↑{network.get('upload_kb_per_s', 0)} KB/s")
        if data.get("uptime"):
            parts.append(f"开机{data['uptime']}")
        self.data_label.setText("  ·  ".join(parts))

    # ---------- 交互 ----------
    def on_card_clicked(self, prompt):
        # 体检类卡片需要额外的进程采样数据，注入到话术里
        if ("系统体检" in prompt or "最占 CPU" in prompt) and self.data.get("top"):
            top_txt = "、".join(f"{n} {c}%" for n, c in self.data["top"][:3])
            prompt += f"\n（我检测到占用最高的程序是：{top_txt}）"
        self.card_clicked.emit(prompt)

    def show_near(self, x, y):
        """显示在桌宠旁边，避免超出屏幕。"""
        screen = self.screen().availableGeometry()
        px = min(max(x - self.width() - 10, screen.left()), screen.right() - self.width())
        py = min(max(y - 80, screen.top()), screen.bottom() - self.height())
        self.move(int(px), int(py))
        self.show()
        self.raise_()
        self.activateWindow()
        # Include process CPU rankings so both the health check and resource card
        # receive actual measurements instead of asking the model to guess.
        self.refresh_data(with_top=True)

    # ---------- 拖动 ----------
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event):
        self._drag_pos = None

    def closeEvent(self, event):
        if self.data_worker is not None:
            self.data_worker.quit()
            self.data_worker.wait(1000)
        super().closeEvent(event)
