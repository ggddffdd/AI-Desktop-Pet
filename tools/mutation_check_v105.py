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
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

BUBBLE = os.path.join(ROOT, "app", "speech_bubble.py")

MUTATIONS = [
    (
        "1. 退回截断：把超出 MAX_LINES 的行砍掉（信息丢失，就是本轮要修的缺陷）",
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
    (
        "2. 窗口不封顶：气泡按全部行数长高（字多就长成一堵墙，挡住桌面）",
        BUBBLE,
        "        visible = min(max(1, n), MAX_LINES)",
        "        visible = max(1, n)",
    ),
    (
        "3. 滚轮不生效：`_scroll` 永远不动（翻页功能等于没有）",
        BUBBLE,
        "        if new_start != getattr(self, \"_scroll\", 0):\n"
        "            self._scroll = new_start\n"
        "            self.update()",
        "        if False:\n"
        "            self._scroll = new_start\n"
        "            self.update()",
    ),
    (
        "4. 指示栏撑成一个字宽：SCROLL_HINT_PAD=30（正文被挤出多一行，多滚一次）",
        BUBBLE,
        "SCROLL_HINT_PAD = 11   # 右侧指示栏宽度（从气泡右边缘算）",
        "SCROLL_HINT_PAD = 30   # 右侧指示栏宽度（从气泡右边缘算）",
    ),
    (
        "5. 改过头：`_scroll` 不做上界夹住（滚到底后切片取到空，画面空白）",
        BUBBLE,
        "        new_start = max(0, min(max_start, getattr(self, \"_scroll\", 0) + step))",
        "        new_start = max(0, getattr(self, \"_scroll\", 0) + step)",
    ),
    (
        "6. 改过头：换新内容不重置 `_scroll`（接上一条的位置，开头永远看不到）",
        BUBBLE,
        "        self._scroll = 0          # 每次显示都从头开始看",
        "        pass  # 每次显示都从头开始看",
    ),
]


def snapshot(path):
    with open(path, "rb") as f:
        return f.read()


def restore(path, data):
    with open(path, "wb") as f:
        f.write(data)


def run_tests():
    """只跑本轮新增的滚轮翻页判据类，让红得精准。"""
    proc = subprocess.run(
        [
            PY, "-m", "pytest", "tests/test_speech_bubble.py::BubbleScrollTests",
            "-q", "--no-header", "-p", "no:cacheprovider",
        ],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def main():
    originals = {}
    for _, path, _, _ in MUTATIONS:
        if path not in originals:
            originals[path] = snapshot(path)

    baseline_code, baseline_out = run_tests()
    if baseline_code != 0:
        print("[ABORT] 基线就不是绿的，先修好再跑变异")
        print(baseline_out[-3000:])
        return 1
    print("[OK] 基线绿")

    results = []
    for label, path, old, new in MUTATIONS:
        src = originals[path].decode("utf-8")
        if old not in src:
            print("[SKIP] 锚点没找到：%s" % label)
            results.append((label, "skip", ""))
            continue
        mutated = src.replace(old, new, 1)
        with open(path, "wb") as f:
            f.write(mutated.encode("utf-8"))
        try:
            code, out = run_tests()
        finally:
            restore(path, originals[path])
        if code != 0:
            first_fail = ""
            for line in out.splitlines():
                if line.startswith("FAILED") or "AssertionError" in line:
                    first_fail = line.strip()[:140]
                    break
            print("[RED ] %s" % label)
            if first_fail:
                print("       %s" % first_fail)
            results.append((label, "red", first_fail))
        else:
            print("[MISS] %s  —— 改坏了测试还是绿的，判据不够用" % label)
            results.append((label, "miss", ""))

    dirty = []
    for path, data in originals.items():
        if snapshot(path) != data:
            dirty.append(path)
    print()
    if dirty:
        print("[FAIL] 还原不干净：%s" % ", ".join(dirty))
        return 1
    print("[OK] 源码逐字节还原干净")

    red = sum(1 for _, s, _ in results if s == "red")
    total = len([1 for _, s, _ in results if s != "skip"])
    print("[SUMMARY] %d/%d 全红" % (red, total))
    return 0 if red == total else 1


if __name__ == "__main__":
    sys.exit(main())
