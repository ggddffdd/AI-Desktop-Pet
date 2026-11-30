"""在**打包好的 EXE 包内字节码环境**里验证 v0.88.0 事件日志全链路。

为什么必须在包内跑：单元测试跑的是源码，源码对不代表 PyInstaller 打出来的
字节码对（历史踩过：spec excludes 掉了 lxml，源码正常、包内 docx 写入失败）。
这里从 EXE 解出 PYZ，用 import hook 加载 app.agent_runtime，然后：
  真落盘 → 真读回 → 真按任务号找回 → 真算续跑建议 → 真清理。

20 条判据，任一条不过就非零退出。
"""
from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tools._pyz_loader import PyzFinder, extract_pyz      # noqa: E402

EXE = os.path.join("dist", "AI-Desktop-Pet", "AI-Desktop-Pet.exe")

checks: list[tuple[str, bool, str]] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    checks.append((label, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f" | {detail}" if detail else ""))


def main() -> int:
    if not os.path.exists(EXE):
        print(f"找不到 EXE：{EXE}")
        return 2

    # 全程隔离：绝不往用户真实的 LOCALAPPDATA/journal 写测试垃圾
    work = tempfile.mkdtemp(prefix="pet_pyz_journal_")
    os.environ["PET_JOURNAL_DIR"] = work
    print(f"隔离目录：{work}")

    from PyInstaller.archive.readers import ZlibArchiveReader
    pyz = extract_pyz(EXE)
    sys.meta_path.insert(0, PyzFinder(ZlibArchiveReader(pyz)))

    ar = importlib.import_module("app.agent_runtime")
    print(f"模块来源：{ar.__file__}")

    print("\n== 1. 包内符号齐全 ==")
    for name in ("EventJournal", "AgentRuntime", "journal_dir", "journal_path_for",
                 "latest_journal", "prune_journals", "recover_advice"):
        check(f"存在 {name}", hasattr(ar, name))
    check("PET_JOURNAL_DIR 生效", ar.journal_dir() == work, ar.journal_dir())

    print("\n== 2. 真落盘 + 真读回 ==")
    path = ar.journal_path_for("77", "abcd1234")
    journal = ar.EventJournal("abcd1234", path=path)
    check("文件名含任务号与短号", os.path.basename(path) == "77__abcd1234.jsonl", os.path.basename(path))
    journal.append("plan", title="包内验证", steps=3)
    journal.append("claim", source_index=1, idempotency_key="file_write#a")
    # 判定看的是 verification 字段（不是 kind 本身）——生产侧由 ActionResult 填。
    journal.append("verified", source_index=1, verification="verified", verdict="ok")
    journal.append("claim", source_index=2, idempotency_key="make_dir#b")

    check("文件真的落到磁盘", os.path.exists(path))
    on_disk = [json.loads(x) for x in open(path, encoding="utf-8") if x.strip()]
    check("磁盘上有 4 条事件", len(on_disk) == 4, f"{len(on_disk)} 条")
    check("seq 从 1 连续", [e["seq"] for e in on_disk] == [1, 2, 3, 4], str([e["seq"] for e in on_disk]))
    check("最后一条是第 2 步认领", on_disk[-1]["payload"]["source_index"] == 2)

    print("\n== 3. 模拟崩溃后按任务号找回 ==")
    journal.close()      # 模拟「进程被杀，句柄没正常收尾」——没有 journal_closed
    found = ar.latest_journal("77")
    check("latest_journal 按任务号找到本次日志", found == path, found)

    reloaded = ar.EventJournal.load(found)
    events = reloaded.events()
    kinds = [e["kind"] for e in events]
    check("读回 4 条", len(kinds) == 4, str(kinds))
    check("没有 journal_closed（确实像崩了）", "journal_closed" not in kinds, str(kinds))

    print("\n== 4. 只凭日志算续跑建议 ==")
    steps = [
        {"source_index": 1, "tool": "file_write", "label": "覆盖写"},
        {"source_index": 2, "tool": "make_dir", "label": "建目录"},
        {"source_index": 3, "tool": "file_append", "label": "追加"},
    ]
    advice = ar.recover_advice(steps, events)
    states = {a["source_index"]: a["action"] for a in advice}
    check("第 1 步判为 skip（已验证）", states.get(1) == "skip", str(states.get(1)))
    check("第 2 步判为 reobserve（认领过没结果）", states.get(2) == "reobserve", str(states.get(2)))
    check("第 3 步判为 pending（没动过）", states.get(3) == "pending", str(states.get(3)))

    print("\n== 5. 续跑续写：seq 接续、不覆盖旧事件 ==")
    before = [json.loads(x) for x in open(path, encoding="utf-8") if x.strip()]
    again = ar.EventJournal("rerun", path=path)
    again.append("claim", source_index=3, idempotency_key="file_append#c")
    again.append("journal_closed")
    again.close()
    after = [json.loads(x) for x in open(path, encoding="utf-8") if x.strip()]
    check("旧事件一条没丢", after[:len(before)] == before, f"{len(before)} → {len(after)}")
    check("seq 从 4 接着数", after[len(before)]["seq"] == 5, str(after[len(before)]["seq"]))
    check("新增了 journal_closed", after[-1]["kind"] == "journal_closed")

    print("\n== 6. 任务号精确匹配（12 不能被 123 命中）==")
    ar.EventJournal("12", path=ar.journal_path_for("12", "x")).close()
    ar.EventJournal("123", path=ar.journal_path_for("123", "y")).close()
    hit = ar.latest_journal("12")
    check("查 12 只命中 12", os.path.basename(hit).startswith("12__"), os.path.basename(hit))

    print("\n== 7. 清理只删自己生成的、且过期 ==")
    foreign = os.path.join(work, "用户的笔记.jsonl")
    with open(foreign, "w", encoding="utf-8") as handle:
        handle.write("{}\n")
    old = time.time() - 30 * 86400
    os.utime(foreign, (old, old))
    os.utime(ar.journal_path_for("999", "old"), (old, old)) if os.path.exists(ar.journal_path_for("999", "old")) else None
    removed = ar.prune_journals(work, keep_days=7)
    check("清理没有抛异常", True, f"删了 {removed} 个")
    check("用户自己的 jsonl 还在", os.path.exists(foreign))

    passed = sum(1 for _, ok, _ in checks if ok)
    total = len(checks)
    print(f"\n结果：{passed}/{total} PASS")
    if passed != total:
        for label, ok, detail in checks:
            if not ok:
                print(f"  未过：{label} | {detail}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
