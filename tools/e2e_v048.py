# -*- coding: utf-8 -*-
"""v0.48.0 真机冒烟：续跑、嘴炮检测顺序、低置信度交主模型，在真实任务库 + 真实对话入口上的验证。

不调用真实大模型（不花大哥的 token）：只在 `app.net.urlopen` 这一层替换应答，
请求体由真实代码构造，验证的是「真正会发到网上的内容」。

入口是真的：ChatPanel.send() / resume_task()、真实的 _on_action_requested、
真实的 SQLite 任务库、真实的模型循环。main.py 里「确认框点允许 → 执行」那一段
用替身代替（不真的往窗口里打字），替身照 main.py 的顺序写日志、回结果。

  1~3. 12 步任务分别以三种方式打断——语音喊停 / 进程被杀 / 接口出错——再点「继续任务」：
        已执行过的步骤不重放，同一工具换参数的下一步放行，12 步各执行一次
  4.   嘴炮：零工具调用却说「已打开…请在确认框确认」→ 真实请求里被催办一次
  5.   意图分类置信度 0.3 → 主模型出场并收到「分类不确定」说明，不再直接追问

用法：python tools/e2e_v048.py
"""
import io
import json
import os
import queue
import sys
import tempfile
import time
import traceback
import urllib.error
from contextlib import redirect_stdout
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import ai_client, config as cfg, task_resume  # noqa: E402

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")


def tool_call(name, arguments=None, call_id="c"):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments or {}, ensure_ascii=False)}}


STEPS = [("type_text", {"text": f"第{n}段"}) for n in range(1, 13)]
PLAN = {"title": "十二步输入", "approval_scope": "low_only", "steps": [
    {"tool": tool, "arguments": arguments, "label": f"输入{text['text']}", "reason": "E2E"}
    for tool, arguments in STEPS
    for text in [arguments]
]}

CONFIG = {
    "ai": {"stream": False, "api_key": "e2e-fake-key", "base_url": "https://example.invalid/v1",
           "model": "deepseek-chat", "provider": "deepseek"},
    "agent": {"max_model_rounds": 40},
    "system": {"enable_env_awareness": False, "enable_intent_recognition": False},
}


class FakeResponse:
    def __init__(self, body):
        self._body = json.dumps(body).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def reply(message):
    usage = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
    return FakeResponse({"choices": [{"message": message}], "usage": usage})


class ScriptedModel:
    """替换 app.net.urlopen：按剧本回一个工具调用或一段文字，并记下每个请求体。"""

    def __init__(self, replay=(), intent_reply=None, answer_only=False):
        self.replay = [tool_call(tool, args, f"replay{n}")
                       for n, (tool, args) in enumerate(replay)]
        self.intent_reply = intent_reply
        self.answer_only = answer_only
        self.requests = []
        self.emitted = []
        self.fail_always = False   # 一直出错：越过代码里的网络重试，直到真的报错
        # 重放的是前 N 步；重放完从第 N+1 步继续，不再从头发。
        self.cursor = len(self.replay)

    def __call__(self, request, config=None, timeout=60):
        if self.fail_always:
            raise urllib.error.URLError("网络连接中断（E2E 模拟）")
        payload = json.loads(request.data.decode("utf-8"))
        self.requests.append(payload)
        if self.intent_reply is not None and "response_format" in payload and "tools" not in payload:
            return reply({"role": "assistant", "content": json.dumps(self.intent_reply, ensure_ascii=False)})
        if "tools" not in payload or self.answer_only:
            return reply({"role": "assistant", "content": "已按要求收尾。"})
        if self.replay:
            call = self.replay.pop(0)
        elif self.cursor < len(STEPS):
            if self.cursor == 0 and not self.emitted:
                call = tool_call("propose_plan", PLAN, "plan")
            else:
                tool, arguments = STEPS[self.cursor]
                self.cursor += 1
                call = tool_call(tool, arguments, f"s{self.cursor}")
        else:
            return reply({"role": "assistant", "content": "十二步都做完了。"})
        self.emitted.append(call)
        return reply({"role": "assistant", "content": "", "tool_calls": [call]})


class Gate:
    """替身：main.py 里确认框点「允许」之后的那一段。电脑操作本身不真做。"""

    def __init__(self, mode=None, stop_after=0):
        self.mode = mode
        self.stop_after = stop_after
        self.queue = queue.Queue()
        self.executed = []        # 续跑/首跑中真正「执行」的动作指纹
        self.begun_unfinished = []  # 进程被杀：写了「开始执行」没写结果
        self.signal = None
        self.begin_ids_ok = True
        self.confirmations = 0

    def on_plan(self, request_id, plan):
        self.queue.put(("plan", request_id, None, plan))

    def on_action(self, request_id, name, details):
        self.queue.put(("action", request_id, name, details))

    def drain(self, chat):
        while True:
            try:
                kind, request_id, name, details = self.queue.get_nowait()
            except queue.Empty:
                return
            if kind == "plan":
                chat.resolve_plan(request_id, True, "E2E 批准计划")
                continue
            self.confirmations += 1
            plan_step = int(details.get("plan_step", 0) or 0)
            action_id = chat.begin_action(
                name, details["label"], plan_step=plan_step, args_key=details["args_key"]
            )
            self.begin_ids_ok = self.begin_ids_ok and action_id > 0
            if self.mode == "crash" and len(self.executed) == self.stop_after and not self.begun_unfinished:
                self.begun_unfinished.append(details["args_key"])
                self.signal = "crash"
                return
            self.executed.append(details["args_key"])
            chat.log_action(
                name, details["label"], True, "已输入", status="completed",
                action_id=action_id, plan_step=plan_step,
            )
            chat.resolve_action(request_id, True, "已输入", status="completed")
            if len(self.executed) == self.stop_after and self.mode in ("stop", "error"):
                self.signal = self.mode


def drive(app, chat, gate, wire):
    """主线程泵事件：worker 线程发来的确认请求由 Gate 在主线程处理（与 main.py 一致）。"""
    worker = chat.worker
    deadline = time.time() + 90
    while worker is not None and worker.isRunning() and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)
        gate.drain(chat)
        if gate.signal == "stop":
            gate.signal = None
            worker.cancel()
        elif gate.signal == "error":
            gate.signal = None
            wire.fail_always = True
        elif gate.signal == "crash":
            break
    for _ in range(200):
        app.processEvents()
        time.sleep(0.005)
    return worker is None or not worker.isRunning()


def tool_messages_of(payload):
    return [m for m in payload.get("messages", []) if m.get("role") == "tool"]


def blocked_count(payload):
    return sum('"blocked_replay"' in str(m.get("content")) for m in tool_messages_of(payload))


def run_interruption_case(app, label, mode, expected_status):
    from app.chat_panel import ChatPanel

    tmp = tempfile.mkdtemp(prefix="pet_e2e_v048_")
    old_db = cfg.MEMORY_DB
    cfg.MEMORY_DB = os.path.join(tmp, "memory.db")
    chat = None
    new_chat = None
    try:
        chat = ChatPanel(CONFIG)
        gate = Gate(mode=mode, stop_after=5)
        wire = ScriptedModel()
        chat.plan_proposed.connect(gate.on_plan)
        chat.action_proposed.connect(gate.on_action)
        with patch("app.chat_panel.cfg.load", return_value=CONFIG), \
                patch("app.net.urlopen", wire), redirect_stdout(io.StringIO()):
            chat.input.setText("把十二段话依次输入")
            chat.send()
            finished = drive(app, chat, gate, wire)
            killed_at = len(wire.requests)
        task_id = int(chat.current_task_id or 0) or max(
            row["id"] for row in chat.memory.task_rows()
        )
        expected_executed = 5
        check(f"[{label}] 计划 12 步已落任务库",
              json.loads(chat.memory.task_row(task_id)["plan_json"] or "{}").get("steps") is not None
              if chat.memory.task_row(task_id)["plan_json"] else False, "")
        check(f"[{label}] 打断前执行了 {expected_executed} 步", len(gate.executed) == expected_executed,
              f"执行 {len(gate.executed)} 步")
        check(f"[{label}] 每个动作执行前都写进了任务日志", gate.begin_ids_ok)

        # ---- 模拟进程被杀：worker 的结果信号不再送达面板（进程已不存在），
        # 任务行保持「运行中」，由新面板启动时恢复——与真机重启一致。
        if mode == "crash":
            chat.current_task_id = 0  # 进程已死，不会有人把任务改成别的状态
            worker = chat.worker
            for signal_name in ("finished_ok", "finished_err", "cancelled"):
                getattr(worker, signal_name).disconnect()
            worker.cancel()
            worker.wait(5000)
            finished = not worker.isRunning()
            check("[进程被杀] 第 6 步写了「开始执行」但没写结果", len(gate.begun_unfinished) == 1)
            status_before = chat.memory.task_row(task_id)["status"]
            check("[进程被杀] 任务行留在「运行中」", status_before == "running", f"status={status_before}")
            new_chat = ChatPanel(CONFIG)
            check("[进程被杀] 新面板启动时把 1 条运行中任务恢复为可续跑", new_chat.recovered_tasks == 1,
                  f"恢复 {new_chat.recovered_tasks} 条")
            active = new_chat
        else:
            active = chat

        check(f"[{label}] 首轮经真实入口 chat.send() 跑通并停下", finished
              and not (mode == "error" and not wire.fail_always),
              f"模型请求 {killed_at} 次" + ("（含网络重试）" if mode == "error" else ""))
        row = active.memory.task_row(task_id)
        actions = active.memory.task_actions(task_id)
        check(f"[{label}] 打断后任务状态 = {expected_status}", row["status"] == expected_status,
              f"status={row['status']}")
        check(f"[{label}] 日志里每个动作行都带参数指纹",
              actions and all(a["args_key"] for a in actions if a["action"] == "type_text"),
              f"{sum(1 for a in actions if not a['args_key'])} 行缺指纹 / 共 {len(actions)} 行")

        done = 5 if mode != "crash" else 6
        gate2 = Gate()
        wire2 = ScriptedModel(replay=STEPS[:done])
        active.plan_proposed.connect(gate2.on_plan)
        active.action_proposed.connect(gate2.on_action)
        with patch("app.chat_panel.cfg.load", return_value=CONFIG), \
                patch("app.net.urlopen", wire2), redirect_stdout(io.StringIO()):
            started = active.resume_task(task_id)
            finished2 = drive(app, active, gate2, wire2) if started else False

        last_user = json.dumps(wire2.requests[0]["messages"][-1:], ensure_ascii=False) if wire2.requests else ""
        check(f"[{label}] 「继续任务」启动成功", started and finished2,
              f"模型请求 {len(wire2.requests)} 次")
        check(f"[{label}] 续跑提示带断点上下文", "断点续跑上下文" in last_user and "已成功完成的动作" in last_user)
        if mode == "error":
            check(f"[{label}] 续跑提示带上次出错原因", "网络连接中断" in last_user)
        if mode == "crash":
            check(f"[{label}] 续跑提示标明第 6 步结果未记录", "执行中，结果未记录" in last_user)
        check(f"[{label}] 模型重发的 {done} 步全部被拦",
              blocked_count(wire2.requests[-1]) == done,
              f"拦截 {blocked_count(wire2.requests[-1])} / 期望 {done}")
        first_keys = set(gate.executed) | set(gate.begun_unfinished)
        check(f"[{label}] 已执行过的步骤一步都没重放",
              not (first_keys & set(gate2.executed)), f"重复 {len(first_keys & set(gate2.executed))} 步")
        check(f"[{label}] 同一工具换参数的第 {done + 1} 步放行并执行",
              gate2.executed and gate2.executed[0] == task_resume.action_key(*STEPS[done]),
              f"续跑后第一步 = {gate2.executed[0][:12] if gate2.executed else '无'}…")
        check(f"[{label}] 续跑执行的是剩下的 {12 - done} 步",
              gate2.executed == [task_resume.action_key(*s) for s in STEPS[done:]],
              f"执行 {len(gate2.executed)} 步")
        every = list(gate.executed) + gate2.executed
        all_keys = [task_resume.action_key(*s) for s in STEPS]
        if mode == "crash":
            # 被杀时正在执行的第 6 步结果未知：续跑不自动重做（同参数重放被拦），
            # 由模型先核对——这是设计要求的安全行为，不算遗漏。
            check(f"[{label}] 除被打断的第 6 步外，其余 11 步各执行一次",
                  sorted(every) == sorted(all_keys[:5] + all_keys[6:]),
                  f"共 {len(every)} 次 / 去重 {len(set(every))}")
            check(f"[{label}] 被打断的第 6 步（结果未知）同参数重放被拦、未自动重做",
                  task_resume.action_key(*STEPS[5]) not in gate2.executed
                  and task_resume.action_key(*STEPS[5]) in first_keys)
        else:
            check(f"[{label}] 全程 12 步各执行一次",
                  sorted(every) == sorted(all_keys),
                  f"共 {len(every)} 次 / 去重 {len(set(every))}")
        check(f"[{label}] 续跑后每个动作仍走确认入口（没有静默执行）",
              gate2.confirmations == 12 - done, f"确认 {gate2.confirmations} 次")
        final = active.memory.task_row(task_id)
        check(f"[{label}] 任务最终状态 = 已完成", final["status"] == "completed",
              f"status={final['status']}")
        check(f"[{label}] 续跑次数 = 1", final["resume_count"] == 1, f"resume_count={final['resume_count']}")
    except Exception as exc:
        check(f"[{label}] 用例不抛异常", False, f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-700:]}")
    finally:
        for panel in (new_chat, chat):
            if panel is not None:
                try:
                    panel.shutdown()
                except Exception:
                    pass
                panel.deleteLater()
        app.processEvents()
        cfg.MEMORY_DB = old_db


def case_hollow_claim_on_wire():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    wire = ScriptedModel()
    replies = [
        {"role": "assistant", "content": "已打开记事本，请在确认框确认。"},
        {"role": "assistant", "content": "我没有发起任何操作。"},
    ]

    def scripted(request, config=None, timeout=60):
        payload = json.loads(request.data.decode("utf-8"))
        wire.requests.append(payload)
        return reply(replies[len(wire.requests) - 1])

    worker = ai_client.ChatWorker(CONFIG, [{"role": "user", "content": "打开记事本"}])
    ok, errors = [], []
    worker.finished_ok.connect(ok.append)
    worker.finished_err.connect(errors.append)
    with patch("app.net.urlopen", scripted):
        worker.run()
    second = json.dumps(wire.requests[1]["messages"][-1:], ensure_ascii=False) if len(wire.requests) > 1 else ""
    check("[嘴炮] 谎称待确认被催办一次", len(wire.requests) == 2 and "[系统]" in second
          and "没有调用任何工具" in second, f"请求 {len(wire.requests)} 次")
    check("[嘴炮] 收尾是如实说明，不报错", ok == ["我没有发起任何操作。"] and not errors, str(ok or errors))


def case_low_confidence_on_wire():
    from PySide6.QtWidgets import QApplication

    from app.chat_panel import ChatPanel
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    tmp = tempfile.mkdtemp(prefix="pet_e2e_v048_")
    old_db = cfg.MEMORY_DB
    cfg.MEMORY_DB = os.path.join(tmp, "memory.db")
    conf = json.loads(json.dumps(CONFIG))
    conf["system"]["enable_intent_recognition"] = True
    chat = None
    try:
        chat = ChatPanel(conf)
        # 分类器给 0.3 置信度并说缺对象；以前会直接回一句「你想让我处理哪个目标…」。
        wire = ScriptedModel(
            intent_reply={
                "kind": "delegate", "target": "", "confidence": 0.3,
                "missing_slots": ["target"], "needs_clarification": True, "question": "",
            },
            answer_only=True,
        )
        answers = []
        chat.reply_received.connect(answers.append)
        with patch("app.chat_panel.cfg.load", return_value=conf), \
                patch("app.net.urlopen", wire), redirect_stdout(io.StringIO()):
            chat.input.setText("帮我处理一下")
            chat.send()
            deadline = time.time() + 60
            while chat.worker is not None and chat.worker.isRunning() and time.time() < deadline:
                app.processEvents()
                time.sleep(0.01)
            for _ in range(100):
                app.processEvents()
                time.sleep(0.005)
        kinds = [("分类器" if "response_format" in r else "主模型") for r in wire.requests]
        main_messages = next((r["messages"] for r in wire.requests if "tools" in r), [])
        systems = "\n".join(str(m.get("content")) for m in main_messages if m.get("role") == "system")
        check("[低置信度] 共 2 次请求：分类器 1 次 + 主模型 1 次", kinds == ["分类器", "主模型"], str(kinds))
        check("[低置信度] 主模型收到「分类不确定」说明",
              "分类不确定" in systems and "置信度 0.3 低于阈值 0.65" in systems, "")
        check("[低置信度] 最终回答来自主模型而不是固定追问",
              answers == ["已按要求收尾。"], str(answers))
        rows = chat.memory.task_rows()
        check("[低置信度] 任务记为已完成", rows and rows[0]["status"] == "completed",
              f"status={rows[0]['status'] if rows else '无任务'}")
    except Exception as exc:
        check("[低置信度] 用例不抛异常", False, f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-700:]}")
    finally:
        if chat is not None:
            try:
                chat.shutdown()
            except Exception:
                pass
            chat.deleteLater()
        app.processEvents()
        cfg.MEMORY_DB = old_db


def main():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    for label, mode, status in (("语音喊停", "stop", "cancelled"),
                                ("进程被杀", "crash", "interrupted"),
                                ("接口出错", "error", "failed")):
        print(f"\n--- 12 步任务 · {label}后续跑")
        run_interruption_case(app, label, mode, status)
    for case in (case_hollow_claim_on_wire, case_low_confidence_on_wire):
        print(f"\n--- {case.__name__}")
        try:
            case()
        except Exception as exc:
            check(case.__name__ + " 不抛异常", False,
                  f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-600:]}")
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    failed = [name for name, ok, _ in RESULTS if not ok]
    print(f"\n=== v0.48.0 真机冒烟：{passed} PASS / {len(failed)} FAIL / 共 {len(RESULTS)} 项")
    for name in failed:
        print("   FAIL:", name)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
