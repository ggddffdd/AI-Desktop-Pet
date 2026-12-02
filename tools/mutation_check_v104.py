"""v1.0.4 变异校验：改坏必红，且改过头也要红。

本轮修的缺陷是「气泡太小、字看不见」——字号 14px（脚注级）+ 正文宽 240（只放 12 字）
双重偏小。这类缺陷不会报错、不会崩，只是不好用，所以判据必须钉得死。

变异点设计（双向）：
- 前 3 个还原"原来的小尺寸"，验证新判据真抓得住；
- 后 2 个反向——把修复做过头（字号过大 / 内边距挤没了），
  验证判据不是只顾"越大越好"，防止下次调参调成另一个极端。
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

BUBBLE = os.path.join(ROOT, "app", "speech_bubble.py")

MUTATIONS = [
    (
        "1. 字号退回 14px（脚注级，就是大哥说看不见的那个值）",
        BUBBLE,
        "FONT_PX = 18          # 正文字号",
        "FONT_PX = 14          # 正文字号",
    ),
    (
        "2. 正文宽退回 240（只放 12 字，整句被折行截断）",
        BUBBLE,
        "MAX_TEXT_WIDTH = 340  # 正文最大宽度",
        "MAX_TEXT_WIDTH = 240  # 正文最大宽度",
    ),
    (
        "3. 构造函数里绕开常量、写死 14px（改了常量也没生效）",
        BUBBLE,
        "        font.setPixelSize(FONT_PX)",
        "        font.setPixelSize(14)",
    ),
    (
        "4. 改过头：字号撑到 30px（一条提醒占半屏）",
        BUBBLE,
        "FONT_PX = 18          # 正文字号",
        "FONT_PX = 30          # 正文字号",
    ),
    (
        "5. 改过头：内边距压到 2px（字贴边框，看着憋）",
        BUBBLE,
        "PADDING = 14          # 内边距",
        "PADDING = 2           # 内边距",
    ),
]


def snapshot(path):
    with open(path, "rb") as f:
        return f.read()


def restore(path, data):
    with open(path, "wb") as f:
        f.write(data)


def run_tests():
    """只跑本轮新增的判据类，让红得精准。

    全量跑也能红，但会混进别的类的连带失败（比如字号一改，
    位置/几何的判据也跟着变），那样看不出到底是**哪条判据**抓住了缺陷。
    只跑 BubbleLegibilityTests：红了就一定是「可读性」判据本身生效。
    """
    proc = subprocess.run(
        [
            PY, "-m", "pytest", "tests/test_speech_bubble.py::BubbleLegibilityTests",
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
