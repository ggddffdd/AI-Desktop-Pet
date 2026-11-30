"""v0.88.0 真崩溃续跑 E2E：不用 mock，真写日志、真 kill、真读回。

为什么不用单测模拟：单测里的"崩溃"是我自己造的事件序列，它证明不了
「真进程被强杀后，最后一条 fsync 过的事件还在盘上」。这里用子进程跑真
AgentRuntime + 真 EventJournal，写完关键事件后 os.kill(pid, 9)，父进程
再按任务号找回日志、算续跑建议。

判据（全过才算通过）：
1. 被强杀的子进程没有正常收尾 → latest_journal 能找到它的日志
2. 日志里每条关键事实都在：plan / claim(1) / verified(1) / claim(2)
3. 续跑建议：第 1 步 skip、第 2 步 reobserve、第 3 步 pending
4. crashed=True（没有 journal_closed）
5. 续跑提示里带「事件日志对账」，且不含截图 base64
6. 重启后往同一任务续写，seq 接在上次后面
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(detail)[:400]})
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" :: {detail}" if detail else ""))


CHILD = textwrap.dedent("""
    import os, sys, json
    sys.path.insert(0, %(root)r)
    # 目录用环境变量注入（app.agent_runtime.journal_dir 认它），
    # 这样 E2E 的日志绝不会污染用户真实的 LOCALAPPDATA。
    from app import agent_runtime, workflow
    from app.action_result import normalize_action_result
    from app.agent_runtime import AgentRuntime, EventJournal, journal_path_for

    task_id = "9001"
    path = journal_path_for(task_id, "crashrun")
    plan = workflow.WorkflowPlan([
        {"tool": "open_app", "arguments": {"app": "notepad"},
         "value": {"app": "notepad"}, "label": "打开记事本", "source_index": 1,
         "depends_on": (), "on_fail": "abort", "value_key": "app:notepad",
         "risk": "normal", "reason": "", "undoable": False},
        {"tool": "append_text_file", "arguments": {"path": "x.txt", "content": "a"},
         "value": {"path": "x.txt", "content": "a"}, "label": "追加一行", "source_index": 2,
         "depends_on": (1,), "on_fail": "abort", "value_key": "file:x",
         "risk": "normal", "reason": "", "undoable": True},
        {"tool": "open_file", "arguments": {"path": "x.txt"}, "value": {"path": "x.txt"},
         "label": "打开文件", "source_index": 3, "depends_on": (2,),
         "on_fail": "continue", "value_key": "file:x", "risk": "normal",
         "reason": "", "undoable": False},
    ], "low_only", 3)

    rt = AgentRuntime("crashrun", plan, journal=EventJournal("crashrun", path=path))
    rt.bind_task(task_id)
    rt.claim(1)
    rt.complete(1, normalize_action_result("open_app", "打开成功", verified=True))
    rt.claim(2)          # 认领后立刻被强杀：副作用可能已发生
    print(json.dumps({"path": path}), flush=True)
    os.kill(os.getpid(), 9)
""") % {"root": ROOT}


def main():
    print("=" * 70)
    print("v0.88.0 真崩溃续跑 E2E（真进程 + 真强杀 + 真读盘）")
    print("=" * 70)
    directory = tempfile.mkdtemp(prefix="pet_e2e_journal_")
    child_env = dict(os.environ, PET_JOURNAL_DIR=directory)
    # 父进程也要指向同一目录：latest_journal 走的是 journal_dir()，
    # 不设这个环境变量就会去用户真实目录找，找到的全是别人的日志。
    os.environ["PET_JOURNAL_DIR"] = directory
    try:
        proc = subprocess.run(
            [sys.executable, "-c", CHILD], capture_output=True, text=True,
            timeout=180, env=child_env,
        )
        out = (proc.stdout or "").strip().splitlines()
        check("子进程被强杀（非正常退出）", proc.returncode != 0,
              f"returncode={proc.returncode}")
        check("子进程打印出日志路径", bool(out), out[-1] if out else "无输出")
        if not out:
            return finish()

        # 父进程：按任务号找回日志（模拟重启后的程序行为）
        from app import agent_runtime, task_resume

        latest = agent_runtime.latest_journal("9001", directory)
        check("按任务号找回崩溃那次的日志", bool(latest) and os.path.exists(latest), latest)

        events = agent_runtime.EventJournal.load(latest).events()
        kinds = [e["kind"] for e in events]
        check("日志含 plan 事件（原计划可对账）", "plan" in kinds, kinds)
        check("日志含 claim+verified（第1步已确认完成）",
              "claim" in kinds and "verified" in kinds, kinds)
        check("日志含第2步 claim（认领后崩溃）",
              any(e["kind"] == "claim" and int((e.get("payload") or {})
                                               .get("source_index", 0) or 0) == 2
                  for e in events), kinds)
        check("没有被 journal_closed（确实是崩溃）", "journal_closed" not in kinds, kinds)

        plan = {"title": "打开记事本并追加", "steps": [
            {"tool": "open_app", "label": "打开记事本", "source_index": 1},
            {"tool": "append_text_file", "label": "追加一行", "source_index": 2},
            {"tool": "open_file", "label": "打开文件", "source_index": 3},
        ]}
        advice = task_resume.load_journal_advice("9001", plan, journal_path=latest)
        actions = {s["source_index"]: s["action"] for s in advice["steps"]}
        check("续跑建议：第1步 skip（已验证，不重放）", actions.get(1) == "skip", actions)
        check("续跑建议：第2步 reobserve（结果不明，先核对）",
              actions.get(2) == "reobserve", actions)
        check("续跑建议：第3步 pending（没动过）", actions.get(3) == "pending", actions)
        check("崩溃标记为 True", advice["crashed"] is True, advice["crashed"])

        text = task_resume.build_resume_prompt(
            {"id": 9001, "goal": "打开记事本写一行"}, [], plan, journal_advice=advice
        )
        check("续跑提示含事件日志对账", "事件日志对账" in text, text[:200])
        check("续跑提示含「没有正常收尾」", "没有正常收尾" in text, "")
        check("续跑提示不含截图 base64", "base64" not in text, "")

        # 重启后**接着崩溃那次的文件**续写：seq 必须接上去而不是从 1 重来，
        # 否则按 seq 排序的对账会把新旧事件搅乱。这里直接用真实崩溃文件。
        from app.agent_runtime import AgentRuntime, EventJournal
        from app import workflow

        last_seq = max(int(e.get("seq", 0) or 0) for e in events)
        rt2 = AgentRuntime("resumerun", workflow.WorkflowPlan([], "low_only", 0),
                           journal=EventJournal("resumerun", path=latest))
        new_seq = rt2.journal.append("claim", source_index=2).seq
        check("重启续写 seq 接在崩溃那次之后", new_seq > last_seq,
              f"崩溃最后 seq={last_seq}，续写 seq={new_seq}")
        rt2.close_journal()
        after = agent_runtime.EventJournal.load(latest).events()
        # 新建 runtime 自己会写 plan + claim + journal_closed 三条；关键是
        # **崩溃前那 5 条必须一条不少且未被覆盖**，这才是续跑能对账的前提。
        check("崩溃前的 5 条事件一条没丢",
              after[:len(events)] == events,
              f"崩溃时 {len(events)} 条 → 续写后 {len(after)} 条")
        check("续写后新增了 plan/claim/journal_closed",
              len(after) == len(events) + 3,
              f"崩溃时 {len(events)} 条 → 续写后 {len(after)} 条")
    finally:
        return finish()


def finish():
    total = len(RESULTS)
    passed = sum(1 for r in RESULTS if r["ok"])
    print("=" * 70)
    print(f"结果：{passed}/{total} PASS")
    if passed != total:
        for row in RESULTS:
            if not row["ok"]:
                print(f"  未通过：{row['name']} :: {row['detail']}")
    return 0 if total and passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
