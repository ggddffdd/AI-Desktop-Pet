"""v1.0.3 变异校验：改坏必红，且改过头也要红。

本轮修两个"功能存在但用户永远看不到"的硬伤：
  ① 气泡 4 秒就淡出，而说话时机是人已离开 10 分钟 → 人回来时话没了；
  ② 设置页「AI 生成一句建议」「时段问候+日程」两个勾选框从来没接线 → 勾了也白勾。

变异点设计原则（沿用 v1.0.2）：
- 前 3 个还原"原来的坏行为"，验证新判据真的抓得住；
- 后 2 个反向——把修复做得过头（无限挂着 / 时钟错配），验证判据不是只有单向。
"""
import io
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

BUBBLE = os.path.join(ROOT, "app", "speech_bubble.py")
MAIN = os.path.join(ROOT, "main.py")

MUTATIONS = [
    (
        "1. 气泡退回「弹出即倒计时」（人回来时话已经没了）",
        BUBBLE,
        "        idle = self._safe_idle()\n"
        "        if idle is not None and idle >= RETURN_IDLE_SECONDS:\n"
        "            self._holding = True",
        "        idle = self._safe_idle()\n"
        "        if False:\n"
        "            self._holding = True",
    ),
    (
        "2. 人回来后仍按旧的 3.2~8 秒收（来不及看清）",
        BUBBLE,
        "        shown = int(READ_DELAY_MS + len(self.text) * PER_CHAR_MS)\n"
        "        self._hide_timer.start(max(READ_DELAY_MS, min(MAX_READ_MS, shown)))",
        "        shown = int(MIN_SHOW_MS + len(self.text) * PER_CHAR_MS)\n"
        "        self._hide_timer.start(max(MIN_SHOW_MS, min(MAX_SHOW_MS, shown)))",
    ),
    (
        "3. main 不再传 ai_caller（勾选框变摆设）",
        MAIN,
        "        ai_caller=_bubble_ai_caller,",
        "",
    ),
    (
        "4. 改过头：兜底闹钟关掉，气泡能挂一整夜",
        BUBBLE,
        "            self._hold_timer.start(MAX_HOLD_MS)",
        "            pass",
    ),
    (
        "5. main 不再传 event_reader（日程变摆设）",
        MAIN,
        "        event_reader=_bubble_event_reader,",
        "",
    ),
]


def snapshot(path):
    with open(path, "rb") as f:
        return f.read()


def restore(path, data):
    with open(path, "wb") as f:
        f.write(data)


def run_tests():
    proc = subprocess.run(
        [PY, "-m", "pytest", "tests/test_speech_bubble.py", "-q", "--no-header", "-p", "no:cacheprovider"],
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
        print(baseline_out[-2000:])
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
                    first_fail = line.strip()[:120]
                    break
            print("[RED ] %s" % label)
            if first_fail:
                print("       %s" % first_fail)
            results.append((label, "red", first_fail))
        else:
            print("[MISS] %s  —— 改坏了测试还是绿的，判据不够用" % label)
            results.append((label, "miss", ""))

    # 逐字节核实还原干净（不用 git restore）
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
