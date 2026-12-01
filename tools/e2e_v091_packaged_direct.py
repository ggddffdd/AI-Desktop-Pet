"""在打包好的 EXE 包内字节码里验证 v0.91.0 直调事件链路。

源码对不代表 PyInstaller 打出来的字节码对（历史踩过 spec 排除依赖）。
这里从 EXE 解出 PYZ，用 import hook 加载包内 app.agent_runtime，真落盘
v0.91 格式的直调事件（origin=direct），真读回、真对账判 skip。

判据（全过才算通过）：
1. 包内 ChatWorker 有 _ensure_task_journal / _task_journal_action 新方法
2. 包内 task_resume 有工具名兜底（format_journal_advice 源码含 step.get("tool")）
3. 真落盘 origin=direct 的 claim+verified，读回字段齐全
4. recover_advice 判 skip，不重放
5. 续跑提示显示工具名而非「（未命名）」
"""
from __future__ import annotations

import importlib
import os
import sys
import tempfile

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

    work = tempfile.mkdtemp(prefix="pet_pyz_v091_")
    os.environ["PET_JOURNAL_DIR"] = work
    print(f"隔离目录：{work}")

    from PyInstaller.archive.readers import ZlibArchiveReader
    pyz = extract_pyz(EXE)
    sys.meta_path.insert(0, PyzFinder(ZlibArchiveReader(pyz)))

    ar = importlib.import_module("app.agent_runtime")
    tr = importlib.import_module("app.task_resume")
    ac = importlib.import_module("app.ai_client")
    print(f"模块来源：{ar.__file__}")

    print("\n== 1. 包内方法/兜底符号 ==")
    check("包内 ChatWorker 有 _ensure_task_journal",
          hasattr(ac.ChatWorker, "_ensure_task_journal"))
    check("包内 ChatWorker 有 _task_journal_action",
          hasattr(ac.ChatWorker, "_task_journal_action"))
    check("包内 task_resume 可加载", callable(tr.format_journal_advice),
          "工具名兜底在下方 prompt 判据里按运行时行为验证")

    print("\n== 2. 真落盘直调事件 + 对账 ==")
    from app import task_resume as resume_runtime
    path = os.path.join(work, "91__run.jsonl")
    j = ar.EventJournal("91", path=path)
    j.append("task_start", task_label="91", run_id="run")
    j.append("claim", source_index=1001, tool="rebuild_index",
             idempotency_key=resume_runtime.action_key("rebuild_index", {}),
             origin="direct")
    j.append("verified", source_index=1001, tool="rebuild_index",
             idempotency_key=resume_runtime.action_key("rebuild_index", {}),
             origin="direct", verification="verified", execution_status="executed")
    j.append("journal_closed", write_errors=0)
    j.close()

    events = ar.EventJournal.load(path).events()
    check("claim+verified 落盘且 origin=direct",
          all(e["payload"].get("origin") == "direct"
              for e in events if e["kind"] in ("claim", "verified")),
          [e["kind"] for e in events])
    advice = ar.recover_advice([], events)
    check("recover_advice 判 skip 不重放",
          len(advice) == 1 and advice[0]["action"] == "skip", advice)

    advice2 = tr.load_journal_advice("91", journal_path=path)
    prompt = tr.format_journal_advice(advice2)
    check("续跑提示显示工具名而非「（未命名）」",
          "rebuild_index" in prompt and "（未命名）" not in prompt, prompt[:200])
    check("正常收尾不误报崩溃", not advice2.get("crashed"))

    ok = sum(1 for _l, o, _d in checks if o)
    print("=" * 60)
    print(f"结果：{ok}/{len(checks)} 通过")
    return 0 if ok == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
