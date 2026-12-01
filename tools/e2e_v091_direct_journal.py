"""v0.91.0 真机 E2E：逐个直调任务真跑、真落盘、真读回对账。

不用 mock journal——真跑 ChatWorker 的直调路径（call_api 可 mock，因为是
外部模型；journal 与事件写入全是真代码），每条事件真 fsync 落盘，父进程真
读回按任务号对账。

崩溃不丢的机制由 v0.88 的 e2e_v088_journal_crash.py 用真 SIGKILL 证明过
（append 即 write+flush+fsync，进程被杀最后一条仍在盘上）；本脚本接的是
新链路：v0.88 之前直调任务根本没有日志，现在有，且内容能直接喂给
recover_advice 算出 skip，续跑提示如实标注。

判据（全过才算通过）：
1. 直调任务留下 <任务号>__<短号>.jsonl（不需要 propose_plan）
2. task_start / claim / verified / journal_closed 全部真落盘
3. claim/verified 字段统一（source_index/tool/idempotency_key/verification）
4. recover_advice 判已完成动作 skip，绝不重放
5. 续跑提示带「事件日志对账」且正常收尾不误报崩溃
6. 无任务号时一个文件都不落（不污染 unknown__*.jsonl）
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
    os.environ["PET_JOURNAL_DIR"] = __JOURNAL_DIR__
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from unittest.mock import patch
    from PySide6.QtWidgets import QApplication
    from app import ai_client

    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)

    def tool_call(name, arguments=None, call_id="c1"):
        return {"id": call_id, "type": "function",
                "function": {"name": name,
                             "arguments": json.dumps(arguments or {}, ensure_ascii=False)}}

    def run_worker(task_label, tag):
        config = {"ai": {"stream": False}, "agent": {"max_model_rounds": 3}}
        worker = ai_client.ChatWorker(
            config, [{"role": "user", "content": "重建索引"}], task_label=task_label)

        def on_action(request_id, name, arguments):
            worker.resolve_action(request_id, True, "已重建索引。", status="completed")
        worker.action_requested.connect(on_action)

        replies = [
            {"role": "assistant", "content": "", "tool_calls": [tool_call("rebuild_index", {})]},
            {"role": "assistant", "content": "已重建索引"},
        ]
        def fake_call(_config, _outgoing, **_kwargs):
            return replies.pop(0) if replies else {"role": "assistant", "content": "完成"}

        with patch.object(ai_client, "call_api", side_effect=fake_call):
            worker.run()   # 真跑：入口建日志 → 直调记 claim/verified → finally 收尾

    run_worker("12", "with_task")
    run_worker("", "no_task")   # 无任务号：不该落盘
    sys.stdout.write("CHILD_DONE\\n")
    sys.stdout.flush()
""") % {"root": ROOT}


def main():
    journal_dir = tempfile.mkdtemp(prefix="pet_v091_e2e_")
    try:
        child = CHILD.replace("__JOURNAL_DIR__", json.dumps(journal_dir))
        proc = subprocess.run(
            [sys.executable, "-c", child], cwd=ROOT,
            capture_output=True, text=True, timeout=60,
            env=dict(os.environ, PET_JOURNAL_DIR=journal_dir, QT_QPA_PLATFORM="offscreen"),
        )
        check("子进程真实执行完成", "CHILD_DONE" in proc.stdout,
              proc.stdout[-200:] + proc.stderr[-300:])

        from app import agent_runtime, task_resume
        files = [f for f in os.listdir(journal_dir) if f.endswith(".jsonl")]
        check("判据6：无任务号不落盘", files and all(f.startswith("12__") for f in files),
              files)

        path = agent_runtime.latest_journal("12", directory=journal_dir)
        check("判据1：直调任务留下日志", bool(path), path)
        if not path:
            return finish()

        events = agent_runtime.EventJournal.load(path).events()
        kinds = [e["kind"] for e in events]
        check("判据2：关键事件齐全",
              all(k in kinds for k in ("task_start", "claim", "verified", "journal_closed")),
              kinds)
        claims = [e for e in events if e["kind"] == "claim"]
        verified = [e for e in events if e["kind"] == "verified"]
        check("判据3a：claim 字段统一",
              bool(claims) and all(
                  claims[0]["payload"].get(k) for k in
                  ("source_index", "tool", "idempotency_key")
              ) and claims[0]["payload"].get("origin") == "direct", claims[:1])
        check("判据3b：verified 字段统一",
              bool(verified) and verified[0]["payload"].get("verification") == "verified"
              and verified[0]["payload"].get("execution_status") == "executed", verified[:1])

        advice = agent_runtime.recover_advice([], events)
        check("判据4a：对账得到一条建议", len(advice) == 1, advice)
        check("判据4b：已完成动作判 skip 不重放",
              bool(advice) and advice[0]["action"] == "skip", advice)

        # 父进程没设 PET_JOURNAL_DIR（日志在临时目录），显式传路径避免读到
        # 用户真实目录里别人的日志（v0.88 E2E 踩过同样的假绿坑）。
        advice2 = task_resume.load_journal_advice("12", journal_path=path)
        prompt = task_resume.format_journal_advice(advice2)
        check("判据5a：续跑提示带对账", "事件日志对账" in prompt, prompt[:200])
        check("判据5b：正常收尾不误报崩溃", not advice2.get("crashed"), advice2)
    finally:
        shutil.rmtree(journal_dir, True)
    return finish()


def finish():
    ok = sum(1 for r in RESULTS if r["ok"])
    print("=" * 60)
    print(f"结果：{ok}/{len(RESULTS)} 通过")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
