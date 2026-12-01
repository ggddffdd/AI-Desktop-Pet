"""纯文本小工具——不依赖 Qt / 网络 / 模型，可在无显示环境单独导入。

拆出动机（2026-12-01）：``_pinyin_of`` 原本住在 ``app/voice.py``，而 voice.py 顶层
import 了 PySide6（QtCore/QtGui/QtMultimedia/QtWidgets）。记忆层的
``similar_fact_keys`` 只用到这一个纯字符串函数，却被拖着依赖整个图形库——本机有
GUI 无感，但要在无显示环境（脚本/服务器/CI）单独跑记忆层，就得连 Qt 一起装。
这里放无 Qt 的实现，voice 反过来 import 它，依赖方向倒过来。

保持函数原名 ``_pinyin_of`` 不动：voice 里还有多处调用、测试也 patch 这个名字，
改名只会徒增改动面。
"""


def _pinyin_of(text):
    """中文转无声调拼音拼接串（纯离线，不依赖网络/模型）；非中文原样返回小写。

    失败（缺库或非字符串）时返回 None，调用方据此跳过拼音层、不中断主流程——
    拼音匹配是锦上添花的兜底，不是必须依赖项。

    pypinyin 延迟导入：本模块导入时不加载第三方库，缺库时也不影响 import 成功。
    """
    if not isinstance(text, str) or not text:
        return None
    try:
        from pypinyin import lazy_pinyin
        return "".join(lazy_pinyin(text)).lower()
    except Exception:
        return None
