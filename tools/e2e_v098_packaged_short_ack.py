"""包内验证 v0.98.0 短承接词锚定逻辑进了 EXE。

背景：修「查」串台到点名 Agent 名册的事故。判据全部从包内 PYZ 真 import 模块，
不查源码文件——确认打包进去的字节码就是新版逻辑。

判据：
1. app.intent / app.brain.prompts 从包内（PYZ）加载
2. app.intent 有 is_short_ack / previous_turn_anchor / short_ack_anchor 且行为正确
3. previous_turn_anchor 取 AI 收尾提问（非首句背景）
4. 短承接词铁律、收紧触发的标注都在包内 SYSTEM_PROMPT
5. 包内 prompt 不再含真实 Agent 名「小臭玩AI」（消除记忆锚）
6. agent_scan 工具描述已去掉宽泛 check 措辞
"""
from __future__ import annotations

import importlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tools._pyz_loader import PyzFinder, extract_pyz  # noqa: E402

EXE = os.path.join("dist", "AI-Desktop-Pet", "AI-Desktop-Pet.exe")
checks: list[tuple[str, bool, str]] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    checks.append((label, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f" | {detail}" if detail else ""))


def main() -> int:
    if not os.path.exists(EXE):
        print(f"找不到 EXE：{EXE}")
        return 2

    from PyInstaller.archive.readers import ZlibArchiveReader
    pyz = extract_pyz(EXE)
    reader = ZlibArchiveReader(pyz)
    sys.meta_path.insert(0, PyzFinder(reader))

    intent = importlib.import_module("app.intent")
    prompts = importlib.import_module("app.brain.prompts")
    check("app.intent 来自包内", "<pyz>" in (intent.__file__ or ""), intent.__file__ or "")
    check("app.brain.prompts 来自包内", "<pyz>" in (prompts.__file__ or ""), prompts.__file__ or "")

    # 2. 短承接词识别
    for tok in ("查", "好", "嗯", "对", "继续"):
        check(f"is_short_ack({tok!r})==True", intent.is_short_ack(tok))
    for tok in ("查下那14项自启", "帮我关掉自启", "查一下进程"):
        check(f"is_short_ack({tok!r})==False（长输入不误判）", not intent.is_short_ack(tok))

    # 3. 锚定取收尾提问，非首句背景
    hist = [{"role": "assistant",
             "content": "刚开机 5 分钟内存 78% 偏高。要我帮你查下那 14 项自启里有啥可以关的吗？"}]
    anchor = intent.previous_turn_anchor(hist)
    check("previous_turn_anchor 抓收尾提问", "14 项自启" in anchor and "要我帮你查" in anchor, anchor[:80])
    check("previous_turn_anchor 不取首句背景", "78%" not in anchor, anchor[:80])

    full = intent.short_ack_anchor("查", hist)
    check("short_ack_anchor 含承接要求", "承接" in full or "上一轮" in full, full[:100])
    check("short_ack_anchor 含上一轮目标", "14 项自启" in full, full[:100])
    check("short_ack_anchor 无历史→要求反问", "反问" in intent.short_ack_anchor("查", []))

    # 4/5/6. 包内 system prompt
    sp = prompts.SYSTEM_PROMPT
    check("短承接词铁律在包内", "短承接词铁律" in sp)
    check("agent_scan 收紧标注在包内", "v0.98.0 收紧触发" in sp)
    check("真实 Agent 名已从包内 prompt 移除", "小臭玩AI" not in sp and "小臭文AI" not in sp)
    check("中性占位名在包内 prompt", "某GUI助手" in sp)
    check("agent_scan 去掉宽泛 check 措辞", "check whether registered" not in sp)

    passed = sum(1 for _, ok, _ in checks if ok)
    total = len(checks)
    print("=" * 60)
    print(f"判据汇总：{passed}/{total} PASS" + ("（全通过）" if passed == total else "（有 FAIL）"))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
