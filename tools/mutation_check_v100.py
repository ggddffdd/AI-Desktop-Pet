"""v1.0.0 变异校验：说话气泡，改坏必红。

铁律：真实改源码 → 跑对应测试 → 原文精确定位还原（不用 git restore、不用备份覆盖）。
还原判据用源码逐字节比对，与测试环境无关。

覆盖四条最要紧的护栏，每条都对应一个真实判据：
1. 空闲闸门放水（忽略 idle_seconds）→ "人还在打字就不该开口"必须红
2. 夜间静默失效（永远返回 False）→ "夜间全静默"必须红
3. 全屏仍开口（去掉 fullscreen 拦截）→ "全屏不打扰"必须红
4. 小时配额失效（不记刚说过的话）→ "一小时最多一条"必须红
5. 气泡超宽不换行（去掉 60 字上界）→ "超长必须裁到 3 行内"必须红
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

GATE = os.path.join(ROOT, "app", "idle_gate.py")
HINTS = os.path.join(ROOT, "app", "bubble_hints.py")
SCHED = os.path.join(ROOT, "app", "bubble_scheduler.py")
TEST = "tests/test_speech_bubble.py"


def read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def run_tests(spec):
    proc = subprocess.run(
        [PY, "-m", "pytest"] + spec.split() + [
            "-q", "--no-header", "-p", "no:cacheprovider",
        ],
        cwd=ROOT, capture_output=True, text=True, timeout=300,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
    )
    tail = (proc.stdout + proc.stderr).strip().splitlines()[-1:] or [""]
    return proc.returncode == 0, tail[0]


MUTATIONS = [
    # 1. 空闲判定放水：不管空闲多久都算"人不在" → busy 判据必须红
    ("1 空闲闸门放水（忽略 idle_seconds）", GATE,
     "        need = self._config[\"idle_seconds\"]\n"
     "        if idle < need:\n"
     "            return False, \"busy\"\n"
     "        return True, \"idle\"",
     "        need = self._config[\"idle_seconds\"]\n"
     "        if idle < 0:\n"
     "            return False, \"busy\"\n"
     "        return True, \"idle\""),
    # 2. 夜间静默永远不生效 → 夜间判据必须红
    ("2 夜间静默失效", GATE,
     "    def is_quiet_time(self, now=None):\n"
     "        \"\"\"是否处于夜间静默时段。now 为 epoch 秒，默认取真实时钟。\"\"\"\n"
     "        stamp = self._clock() if now is None else now\n"
     "        local = time.localtime(stamp)\n"
     "        minutes = local.tm_hour * 60 + local.tm_min\n"
     "        return in_quiet_hours(minutes, self._config[\"quiet_start\"], self._config[\"quiet_end\"])",
     "    def is_quiet_time(self, now=None):\n"
     "        \"\"\"是否处于夜间静默时段。now 为 epoch 秒，默认取真实时钟。\"\"\"\n"
     "        return False"),
    # 3. 全屏不再拦截 → 全屏判据必须红
    ("3 全屏不再拦截", GATE,
     "        if fullscreen:\n"
     "            return False, \"fullscreen\"\n",
     "        if False:\n"
     "            return False, \"fullscreen\"\n"),
    # 4. 说过话不记账 → 小时配额判据必须红
    ("4 小时配额不记账", SCHED,
     "    def _record_fire(self, now):\n"
     "        recent = self._recent_fires(now) + [float(now)]",
     "    def _record_fire(self, now):\n"
     "        recent = self._recent_fires(now)"),
    # 5. 超长不裁 → "长句必须裁到上界内"判据必须红
    ("5 超长不再裁剪", HINTS,
     "    text = \" \".join(str(text or \"\").split())\n"
     "    if len(text) <= limit:\n"
     "        return text\n"
     "    head = text[:limit]",
     "    text = \" \".join(str(text or \"\").split())\n"
     "    if len(text) <= limit:\n"
     "        return text\n"
     "    return text"),
]


def verify_restored(originals):
    return [path for path, text in originals.items() if read(path) != text]


def main():
    print("=" * 68)
    print("v1.0.0 说话气泡变异校验（全红才是好测试）")
    print("=" * 68)
    ok_all = True
    originals = {}
    for _name, path, _old, _new in MUTATIONS:
        if path not in originals:
            originals[path] = read(path)
    for name, path, old, new in MUTATIONS:
        original = originals[path]
        if original.count(old) != 1:
            print(f"[SKIP] {name}：原文定位失败/不唯一（{original.count(old)} 次）")
            ok_all = False
            continue
        write(path, original.replace(old, new, 1))
        try:
            passed, tail = run_tests(TEST)
        finally:
            write(path, original)
        status = "红(期望)" if not passed else "绿(预期红!)"
        print(f"[{status}] {name} :: {tail}")
        if passed:
            ok_all = False
    print("=" * 68)
    dirty = verify_restored(originals)
    if dirty:
        print("[还原后] 不干净：" + ", ".join(dirty))
        ok_all = False
    else:
        print(f"[还原后] 干净（{len(originals)} 个目标文件逐字节一致）")
    print("=" * 68)
    print("结论：" + ("全部变异都能被抓住，源码已完整还原" if ok_all
                     else "有变异没被抓住或源码还原不干净，需修判据"))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
