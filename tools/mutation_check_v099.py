"""v0.99.0 变异校验：拖文件后立刻发送改为异步续跑，改坏必红。

铁律：真实改源码 → 跑对应测试 → 原文精确定位还原（不用 git restore、不用备份覆盖）。
还原判据用源码逐字节比对（沿用 v0.92 修好的方式），与测试环境无关。

覆盖：
- _read_pending_files 塞回 wait(30000) 死等 → 源码判据必须红
- 挂起判定恒假（永不挂起） → "挂起不消费状态"判据必须红
- 预读完成信号去掉 singleShot 续跑 → "信号回来自动续跑"判据必须红

## 本轮修复（锚文本过时 + 工具加固）

**① 第 2 条锚文本过时。** 原锚写的是
`        if self._prefetch_ready() is False:`，但 v0.99 自带的「停止/紧急指令优先」
分支把它变成了 `elif`：

    _intent_now = classify_voice_interrupt(...)
    if _intent_now in ("stop", "emergency"):
        self._deferred_send = False
    elif self._prefetch_ready() is False:        ← 现在形态

于是 `count(old)` 返回 0，变异被**静默 SKIP**——它一个东西都没测，而结论行虽然
保守报「需修判据」，却把 SKIP 和真 MISS 混成一句话，看不出差在哪。
现在锚改成 `elif` 形态，并只锚 `elif ...:` 这一行（不带后续语句），
这样即使分支体以后再变也不会失效。

**② 工具加固。** 接入 `tools/_mutation_harness.py`：
- 注入前先跑**基线闸门**：基线不绿或环境不可用（缺 libEGL / 缺 DLL / 一个用例都没收集到）
  就直接中止，**一条变异都不跑**，绝不把收集错误当红；
- 退出码分类：0=绿 / 1=红（唯一能算"抓住"的）/ 2·3·5=环境不可用；
- SKIP、MISS、环境不可用三种情况在结论里**分开计数**；
- 结论行正则取自真实汇总行（原实现取 `tail[-1]`，实测拿到的是 warning 行，
  等于结论字段从来没信息量）。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from _mutation_harness import Harness, Mutation  # noqa: E402

CHAT = os.path.join(ROOT, "app", "chat_panel.py")
TEST = "tests/test_chat_files.py"

MUTATIONS = [
    # 1. _read_pending_files 塞回 wait(30000) 死等 → AST 源码判据 + wait.assert_not_called 必须红
    Mutation(
        "1 塞回 wait(30000) 死等",
        CHAT,
        "        if cached is not None and cached[0] == paths:\n"
        "            self._prefetched = None\n"
        "            return cached[1], cached[2]\n"
        "        return self._read_files(paths)",
        "        if cached is not None and cached[0] == paths:\n"
        "            self._prefetched = None\n"
        "            return cached[1], cached[2]\n"
        "        if self.file_read_worker is not None and self.file_read_worker.isRunning():\n"
        "            self.file_read_worker.wait(30000)\n"
        "        return self._read_files(paths)",
    ),
    # 2. send 挂起判定恒 False → 永不挂起，send 会消费状态 → 判据必须红
    #    锚必须是 elif（v0.99 的「停止优先」分支把它 from if 改成了 elif）。
    Mutation(
        "2 挂起判定恒假（永不挂起）",
        CHAT,
        "        elif self._prefetch_ready() is False:\n",
        "        elif False:\n",
    ),
    # 3. 预读完成不再触发续跑 → "信号回来自动续跑"判据必须红
    Mutation(
        "3 去掉 singleShot 续跑",
        CHAT,
        "        if self._deferred_send:\n"
        "            self._deferred_send = False\n"
        "            QTimer.singleShot(0, self.send)",
        "        if self._deferred_send:\n"
        "            self._deferred_send = False",
    ),
]


def main():
    harness = Harness(title="v0.99.0 变异校验（全红才是好测试）", spec=TEST)
    harness.run(MUTATIONS).report()
    return harness.exit_code()


if __name__ == "__main__":
    sys.exit(main())
