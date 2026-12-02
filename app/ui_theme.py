"""界面共享刻度：字号 / 字重 / 颜色 / 圆角 / 控件高度。

为什么要有这个文件
------------------
改之前，10 个面板各自手写样式：border-radius 用了 9 种值（3/4/5/6/8/10/14/15/16px），
字号 7 种取值里 10px 和 11px 混用，同一个「说明文字」的灰有三个版本。
问题不是"哪个数不好看"，而是**没有一个共同的说法**——所以每加一个面板就多一套数。

这个文件把已经在用的值收拢成有名字的刻度。**取值刻意保持原样**：
本轮的约定是「修硬伤、视觉零变化」，所以这里不引入新字号、不换主色，
只把散落的数值变成引用，让后续改动有一个可对齐的基准。

三条硬指标（都有实测依据，不是主观判断）
----------------------------------------
1. 控件高度统一：项目里按钮实测 20px、输入框/下拉 22px。同行混排时基线和
   高度都不同，看着就是歪的。统一到一个高度。
2. 说明文字对比度 ≥4.5（WCAG 正文门槛）：原用 #888780 在白底只有 3.61、
   #777777 只有 4.48，小字号压上去偏虚。#5F5E5A 在所有底色上 ≥5.64，
   而且它本来就是项目里用过的色，视觉跳动最小。
3. 中文字体：原先只有气泡指定了 Microsoft YaHei UI，其它面板走系统默认，
   中文渲染不统一。这里统一，缺字时按顺序回退。
"""

# ---- 字号（沿用现有取值，不新增）------------------------------------
# 面板标题
FONT_TITLE = 20
# 小节标题 / 正文（项目里 9pt 是主字号，保持不变）
FONT_BODY = 9
# 小号说明、标签、徽标
FONT_SMALL = 8

# ---- 字重 -----------------------------------------------------------
WEIGHT_NORMAL = 400
WEIGHT_MEDIUM = 500
WEIGHT_SEMI = 600      # 现有代码里唯一的强调字重，保持不变
WEIGHT_BOLD = 700

# ---- 控件高度 -------------------------------------------------------
# 实测：QPushButton 20px、QLineEdit/QComboBox 22px。统一到 22px 是取两者中
# 较大的那个——缩小按钮比放大输入框更容易让文字贴边。
CONTROL_HEIGHT = 22

# ---- 圆角 -----------------------------------------------------------
# 原先 9 种值。收拢成三档，对应三种用途，数值全部来自现有代码，没有新造。
RADIUS_SMALL = 4       # 进度条、小徽标
RADIUS_MEDIUM = 6      # 按钮、输入框、标签
RADIUS_LARGE = 10      # 卡片、浮层

# ---- 文字颜色 -------------------------------------------------------
# 主文字：项目里已在用的深灰
TEXT_PRIMARY = "#444441"
# 次要文字：原来是 #777777（对比度 4.48，差一点达标）→ 换成达标的深一档
TEXT_SECONDARY = "#5F5E5A"
# 说明/提示小字：原来是 #888780（3.61，明显不足）→ 同上
TEXT_MUTED = "#5F5E5A"
# 成功 / 警告（沿用现有）
TEXT_SUCCESS = "#2E7D32"
TEXT_WARNING = "#9A6A00"

# ---- 中文字体 -------------------------------------------------------
# Microsoft YaHei UI 是 Win11 自带，不增加打包体积。回退顺序覆盖旧系统。
FONT_FAMILY_STACK = (
    "Microsoft YaHei UI",
    "Microsoft YaHei",
    "PingFang SC",
    "Noto Sans CJK SC",
)

FONT_STYLE_SHEET = "font-family: '%s';" % FONT_FAMILY_STACK[0]


def font_css(size=None, weight=None, color=None):
    """拼一段字体样式，避免各处手写顺序不一致（color 必须写在 font-* 之后）。

    只拼传进来的项，没传的保持继承——这样替换老代码时可以逐项迁移，
    不会因为顺手补默认值而悄悄改变外观。
    """
    parts = []
    if size is not None:
        parts.append("font-size: %dpx" % int(size))
    if weight is not None:
        parts.append("font-weight: %d" % int(weight))
    if color is not None:
        parts.append("color: %s" % color)
    return ";".join(parts) + (";" if parts else "")


def control_height_css(height=None):
    return "min-height: %dpx; max-height: %dpx;" % (
        int(height or CONTROL_HEIGHT), int(height or CONTROL_HEIGHT)
    )


def apply_control_height(*widgets, height=None):
    """把一批控件锁到同一高度，修「按钮 20px、输入框 22px」的同行错位。

    只设 min/max-height，不改字体和内边距——这样视觉基本不变，只是高度对齐了。
    返回传入的控件，方便链式调用。
    """
    css = control_height_css(height)
    for widget in widgets:
        if widget is None:
            continue
        old = widget.styleSheet() or ""
        if "min-height" in old:            # 已经有了就不再叠加
            continue
        widget.setStyleSheet((old + (";" if old and not old.endswith(";") else "") + css))
    return widgets


def muted_label_style():
    """说明文字：达标对比度 + 不改变字号。"""
    return "color: %s;" % TEXT_MUTED


def pick_font_family(available):
    """从可用字体里挑第一个能用的；都没有则退回空串（交给系统默认）。

    ``available`` 传 ``QFontDatabase.families()`` 的结果。做成纯函数是为了
    能在没有 GUI 的环境里直接测。
    """
    family_set = {str(item) for item in (available or ())}
    for candidate in FONT_FAMILY_STACK:
        if candidate in family_set:
            return candidate
    return ""
