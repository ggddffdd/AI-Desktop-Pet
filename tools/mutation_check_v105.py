"""v1.0.5 变异校验：滚轮翻页的判据必须真抓得住「字多读不完」。

本轮修的缺陷是「字多了看不到后半句」——旧实现把超过 MAX_LINES 的行
直接砍掉补「…」。这类缺陷同样**不报错、不崩**，只是悄悄丢信息，
所以判据要钉死：全文必须保留、窗口必须封顶、滚轮必须能滚到底。

变异点设计（双向）：
- 前 4 个还原缺陷形态（重新截断、窗口不封顶、滚轮不生效、指示栏吃掉文字宽度）；
- 后 2 个反向——把修复做过头（`_scroll` 越界、气泡无限变高），
  验证判据不是只顾「能滚就行」，防止调成另一个极端。

跑测试的范围限定 `BubbleScrollTests`：红了就一定是本轮判据生效，
不会混进别的类的连带失败。

注入前由 `_mutation_harness` 跑基线闸门——环境不可用（Qt 平台插件加载失败等）
时直接中止，绝不把收集错误当红。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from _mutation_harness import Harness, Mutation  # noqa: E402

BUBBLE = os.path.join(ROOT, "app", "speech_bubble.py")
TEST = "tests/test_speech_bubble.py::BubbleScrollTests"

MUTATIONS = [
    Mutation(
        "1 退回截断：把超出 MAX_LINES 的行砍掉（信息丢失，就是本轮要修的缺陷）",
        BUBBLE,
        "        lines = self._wrap_lines(text, MAX_TEXT_WIDTH)\n"
        "        if not lines:\n"
        "            return [], 0, 0\n",
        "        lines = self._wrap_lines(text, MAX_TEXT_WIDTH)\n"
        "        if not lines:\n"
        "            return [], 0, 0\n"
        "        if len(lines) > MAX_LINES:\n"
        "            lines = lines[:MAX_LINES - 1] + [lines[MAX_LINES - 1][:-1] + \"…\"]\n",
    ),
    Mutation(
        "2 窗口不封顶：气泡按全部行数长高（字多就长成一堵墙，挡住桌面）",
        BUBBLE,
        "        visible = min(max(1, n), MAX_LINES)",
        "        visible = max(1, n)",
    ),
    Mutation(
        "3 滚轮不生效：`_scroll` 永远不动（翻页功能等于没有）",
        BUBBLE,
        "        if new_start != getattr(self, \"_scroll\", 0):\n"
        "            self._scroll = new_start\n"
        "            self.update()",
        "        if False:\n"
        "            self._scroll = new_start\n"
        "            self.update()",
    ),
    Mutation(
        "4 指示栏撑成一个字宽：SCROLL_HINT_PAD=30（正文被挤出多一行，多滚一次）",
        BUBBLE,
        "SCROLL_HINT_PAD = 11   # 右侧指示栏宽度（从气泡右边缘算）",
        "SCROLL_HINT_PAD = 30   # 右侧指示栏宽度（从气泡右边缘算）",
    ),
    Mutation(
        "5 改过头：`_scroll` 不做上界夹住（滚到底后切片取到空，画面空白）",
        BUBBLE,
        "        new_start = max(0, min(max_start, getattr(self, \"_scroll\", 0) + step))",
        "        new_start = max(0, getattr(self, \"_scroll\", 0) + step)",
    ),
    Mutation(
        "6 改过头：换新内容不重置 `_scroll`（接上一条的位置，开头永远看不到）",
        BUBBLE,
        "        self._scroll = 0          # 每次显示都从头开始看",
        "        pass  # 每次显示都从头开始看",
    ),
]


def main():
    harness = Harness(title="v1.0.5 变异校验：滚轮翻页读得完", spec=TEST)
    harness.run(MUTATIONS).report()
    return harness.exit_code()


if __name__ == "__main__":
    sys.exit(main())
