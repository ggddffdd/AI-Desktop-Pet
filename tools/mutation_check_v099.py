"""v0.99.0 变异校验：拖文件后立刻发送改为异步续跑，改坏必红。

铁律：真实改源码 → 跑对应测试 → 原文精确定位还原（不用 git restore、不用备份覆盖）。
还原判据用源码逐字节比对（沿用 v0.92 修好的方式），与测试环境无关。

覆盖：
- _read_pending_files 塞回 wait(30000) 死等 → 源码判据必须红
- 挂起判定恒 False（永不挂起） → "挂起不消费状态"判据必须红
- 预读完成信号去掉 singleShot 续跑 → "信号回来自动续跑"判据必须红
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
CHAT = os.path.join(ROOT, "app", "chat_panel.py")
TEST = "tests/test_chat_files.py"


def read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def run_tests(spec):
    proc = subprocess.run(
        [PY, "-m", "pytest"] + spec.split() + ["-q", "--no-header", "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True, timeout=300,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
    )
    tail = (proc.stdout + proc.stderr).strip().splitlines()[-1:] or [""]
    return proc.returncode == 0, tail[0]


MUTATIONS = [
    # 1. _read_pending_files 塞回 wait(30000) 死等 → AST 源码判据 + wait.assert_not_called 必须红
    ("1 塞回 wait(30000) 死等", CHAT,
     "        if cached is not None and cached[0] == paths:\n"
     "            self._prefetched = None\n"
     "            return cached[1], cached[2]\n"
     "        return self._read_files(paths)",
     "        if cached is not None and cached[0] == paths:\n"
     "            self._prefetched = None\n"
     "            return cached[1], cached[2]\n"
     "        if self.file_read_worker is not None and self.file_read_worker.isRunning():\n"
     "            self.file_read_worker.wait(30000)\n"
     "        return self._read_files(paths)"),
    # 2. send 挂起判定恒 False → 永不挂起，send 会消费状态 → 判据必须红
    ("2 挂起判定恒假（永不挂起）", CHAT,
     "        if self._prefetch_ready() is False:\n"
     "            was_deferred = self._deferred_send",
     "        if False:\n"
     "            was_deferred = self._deferred_send"),
    # 3. 预读完成不再触发续跑 → "信号回来自动续跑"判据必须红
    ("3 去掉 singleShot 续跑", CHAT,
     "        if self._deferred_send:\n"
     "            self._deferred_send = False\n"
     "            QTimer.singleShot(0, self.send)",
     "        if self._deferred_send:\n"
     "            self._deferred_send = False"),
]


def verify_restored(originals):
    return [path for path, text in originals.items() if read(path) != text]


def main():
    print("=" * 68)
    print("v0.99.0 变异校验（全红才是好测试）")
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
