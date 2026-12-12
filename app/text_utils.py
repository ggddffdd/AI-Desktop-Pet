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


def _char_reading_sets(text):
    """逐字返回该字全部无声调读音的集合列表；失败返回 None。

    和 ``_pinyin_of`` 的差别是消歧口径：后者对整词调用 ``lazy_pinyin``，多音字
    会按常见词组定音（「质朴」→ zhi piao），于是 ASR 把「智谱」听成「质朴」
    时拼音对不上。这里对**每个字**单独调用 ``pinyin(heteronym=True)``，拿到的
    是字典里该字的全部读音（「朴」含 pu/piao/po），因此同音误听能对齐。

    为什么不用 ``pinyin(text, heteronym=True)``：整词调用仍会按词组语境消歧
    （实测「质朴青言」的「朴」只剩 piao），必须逐字调用才保留全部读音。

    只取声母韵母（Style.NORMAL 无声调），避免声调差异干扰同音判定。缺库或
    非中文时返回 None，调用方跳过这一层、不中断主流程。
    """
    if not isinstance(text, str) or not text:
        return None
    try:
        from pypinyin import pinyin, Style
        result = []
        for char in text:
            rows = pinyin(char, heteronym=True, style=Style.NORMAL)
            readings = set(rows[0]) if rows else set()
            result.append(readings if readings else {char.lower()})
        return result
    except Exception:
        return None


def edit_distance_le(a, b, limit=1):
    """标准动态规划编辑距离，判断是否 ≤ limit；超过立刻判负不继续算，省时间。"""
    if abs(len(a) - len(b)) > limit:
        return False
    if a == b:
        return True
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            if ca == cb:
                curr[j] = prev[j - 1]
            else:
                curr[j] = 1 + min(prev[j - 1], prev[j], curr[j - 1])
        prev = curr
        if min(prev) > limit:
            return False
    return prev[-1] <= limit


def reading_sets_match(seg_sets, name_sets, limit=0):
    """逐字读音集合按位相交，不一致字数 ≤ limit 则命中。

    和 ``edit_distance_le`` 的差别只在「同一个字怎么算相等」：这里每个字的
    读音是一个集合（多音字全部读音），两集合有交集即该字一致。长度差直接算
    不一致字数，超过 limit 判负——和编辑距离的长度剪枝同一口径。

    ``_char_reading_sets`` 失败返回 None，这里保守判负，不猜。
    """
    if not seg_sets or not name_sets:
        return False
    if abs(len(seg_sets) - len(name_sets)) > limit:
        return False
    mismatch = abs(len(seg_sets) - len(name_sets))
    for seg_readings, name_readings in zip(seg_sets, name_sets):
        if not (seg_readings & name_readings):
            mismatch += 1
            if mismatch > limit:
                return False
    return mismatch <= limit
