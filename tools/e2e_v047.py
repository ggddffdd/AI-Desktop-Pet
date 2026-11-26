# -*- coding: utf-8 -*-
"""v0.47.0 真机冒烟：大脑循环护栏在网络边界 + 真实任务库上的端到端验证。

不调用真实大模型（不花大哥的 token）：只在 `app.net.urlopen` 这一层替换应答，
请求体由真实代码构造，验证的是「真正会发到网上的内容」。

  1. 轮数用尽 → 最后一个请求不带工具定义，任务在真实 SQLite 里记「已中断」
  2. 真实只读工具被熔断：第 5 次起不再执行
  3. 真实墙钟：等用户的 1.5 秒不计时，之后的 1.3 秒计时并超时
  4. 轮内压缩真的减少了请求体体积，且不删消息
  5. 大哥包内配置（旧键 max_steps=6）下，预算是 24 轮 / 60 个动作

用法：python tools/e2e_v047.py
"""
import io
import json
import os
import sys
import tempfile
import time
import traceback
from contextlib import redirect_stdout
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import agent_loop_guard, ai_client, config as cfg, workflow  # noqa: E402

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")


def tool_call(name, arguments=None, call_id="c"):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments or {})}}


class FakeResponse:
    def __init__(self, body):
        self._body = json.dumps(body).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Wire:
    """替换 app.net.urlopen：记录每个请求体；带工具定义的请求回一个工具调用，否则回一段文字。"""

    def __init__(self, name="get_system_status", arguments=None, wrap_up_text="已按要求收尾。"):
        self.requests = []
        self.name = name
        self.arguments = arguments or {}
        self.wrap_up_text = wrap_up_text

    def __call__(self, request, config=None, timeout=60):
        payload = json.loads(request.data.decode("utf-8"))
        self.requests.append(payload)
        usage = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
        if "tools" in payload:
            message = {"role": "assistant", "content": "",
                       "tool_calls": [tool_call(self.name, self.arguments, f"c{len(self.requests)}")]}
        else:
            message = {"role": "assistant", "content": self.wrap_up_text}
        return FakeResponse({"choices": [{"message": message}], "usage": usage})


CONFIG = {
    "ai": {"stream": False, "api_key": "e2e-fake-key", "base_url": "https://example.invalid/v1",
           "model": "deepseek-chat", "provider": "deepseek"},
    "agent": {"max_model_rounds": 3},
    "system": {"enable_env_awareness": False, "enable_intent_recognition": False},
}


def case_rounds_exhausted_on_wire():
    wire = Wire()
    worker = ai_client.ChatWorker(CONFIG, [{"role": "user", "content": "看看系统状态"}])
    ok, errors = [], []
    worker.finished_ok.connect(ok.append)
    worker.finished_err.connect(errors.append)
    with patch("app.net.urlopen", wire):
        worker.run()
    last = wire.requests[-1] if wire.requests else {}
    check("轮数用尽后追加一轮收尾请求", len(wire.requests) == 4, f"请求数 {len(wire.requests)}")
    check("收尾请求不带工具定义", "tools" not in last and "tool_choice" not in last,
          f"顶层键 {sorted(last)}")
    check("收尾请求包含中断说明", "不能调用任何工具" in json.dumps(last.get("messages", [])[-1:], ensure_ascii=False))
    check("正常轮次带工具定义", all("tools" in r for r in wire.requests[:3]))
    check("结果是文字收尾而不是报错", ok and not errors and "任务已中断：模型轮数达到上限（3 轮）" in ok[0],
          (ok[0][:60] if ok else str(errors)))
    check("任务状态 = 已中断", worker.last_run_status == "interrupted")
    check("Authorization 头之外没有密钥进入请求体", "e2e-fake-key" not in json.dumps(wire.requests, ensure_ascii=False))


def case_real_readonly_tool_fused():
    wire = Wire()
    worker = ai_client.ChatWorker(dict(CONFIG, agent={"max_model_rounds": 8}),
                                  [{"role": "user", "content": "看看系统状态"}])
    real = ai_client.run_readonly_tool
    executed = []

    def counting(name, arguments):
        executed.append(name)
        return real(name, arguments)

    ok = []
    worker.finished_ok.connect(ok.append)
    buf = io.StringIO()
    try:
        with patch("app.net.urlopen", wire), patch("app.ai_client.run_readonly_tool", counting), \
                redirect_stdout(buf):
            worker.run()
        last = wire.requests[7]["messages"]  # 第 8 轮的请求（最后一个是收尾请求）
        tool_messages = [m for m in last if m.get("role") == "tool"]
        fused = [m for m in tool_messages if agent_loop_guard.FUSED_STATUS in json.dumps(m, ensure_ascii=False)]
        check("真实只读工具只执行了 4 次", len(executed) == 4, f"执行 {len(executed)} 次")
        check("第 5、6、7 轮拿到熔断回执", len(fused) == 3 and len(tool_messages) == 7,
              f"熔断回执 {len(fused)} 条 / 工具消息 {len(tool_messages)} 条")
        real_results = [m for m in tool_messages if m not in fused]
        check("真实工具返回了内容", len(real_results) == 4 and '"cpu_percent"' in real_results[0]["content"],
              real_results[0]["content"][:70])
    except Exception as exc:
        check("真实只读工具熔断用例不抛异常", False, f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-400:]}")


def case_real_wall_clock():
    rt = workflow.build_workflow(
        [{"tool": "open_app", "arguments": {"app": "notepad"}}],
        lambda t, a, policy=None: (t, dict(a)),
    ).runtime(max_side_effects=5, max_seconds=1)
    rt.start()
    rt.pause_clock()
    time.sleep(1.5)
    paused_ok = True
    try:
        rt.check_limits()
    except workflow.WorkflowError:
        paused_ok = False
    elapsed_paused = rt.elapsed_seconds()
    rt.resume_clock()
    time.sleep(1.3)
    timed_out = False
    try:
        rt.check_limits()
    except workflow.WorkflowError:
        timed_out = True
    check("等用户的 1.5 秒不计时（上限 1 秒不超时）", paused_ok and elapsed_paused < 0.5,
          f"暂停中测得 {elapsed_paused:.2f} 秒")
    check("恢复后的 1.3 秒计时并超时", timed_out, f"恢复后测得 {rt.elapsed_seconds():.2f} 秒")


def case_compaction_shrinks_wire_payload():
    big_text = "界" * 4000
    fake_image = "data:image/png;base64," + "A" * 60000

    def fake_tool(name, arguments):
        return {"ok": True, "result": big_text, "_vision_image_url": fake_image}

    sizes = {}
    for label, enabled in (("压缩", True), ("不压缩", False)):
        wire = Wire()
        # keep_recent_tools=1：前 3 条里只有最近 1 条不折叠，这样 4 轮就能看到折叠效果。
        conf = dict(CONFIG, agent={"max_model_rounds": 4, "repeat_readonly_limit": 50,
                                   "keep_recent_tools": 1})
        worker = ai_client.ChatWorker(conf, [{"role": "user", "content": "看屏幕"}])
        worker.finished_ok.connect(lambda *a: None)
        compaction = (agent_loop_guard.compact_tool_history if enabled
                      else (lambda *a, **k: None))
        with patch("app.net.urlopen", wire), patch("app.ai_client.run_readonly_tool", fake_tool), \
                patch.object(agent_loop_guard, "compact_tool_history", compaction):
            worker.run()
        fourth = wire.requests[3]
        sizes[label] = len(json.dumps(fourth, ensure_ascii=False).encode("utf-8"))
        if label == "压缩":
            msgs = fourth["messages"]
            tool_messages = [m for m in msgs if m.get("role") == "tool"]
            images = sum("image_url" in json.dumps(m, ensure_ascii=False) for m in tool_messages)
            folded = sum(agent_loop_guard.FOLD_MARK in json.dumps(m, ensure_ascii=False)
                         for m in tool_messages)
            message_count = len(msgs)
    saved = 1 - sizes["压缩"] / sizes["不压缩"]
    fixed = sizes["不压缩"] - 3 * (len(fake_image) + 3 * len(big_text))
    print(f"     固定开销（系统提示 + 工具说明）约 {fixed // 1024} KB / 轮")
    check("轮内压缩减少请求体体积", saved >= 0.5, f"第 4 轮请求 {sizes['不压缩'] // 1024} KB → {sizes['压缩'] // 1024} KB（少 {saved:.0%}）")
    check("只保留最近 1 张截图", images == 1, f"截图 {images} 张")
    check("较早的 2 条结果已折叠", folded == 2, f"折叠 {folded} 条")
    check("压缩不删消息", message_count == 7, f"消息 {message_count} 条")


def case_user_packaged_config_budget():
    loaded = {}
    for label, path in (("源码", os.path.join(ROOT, "config.json")),
                        ("包内", os.path.join(ROOT, "dist", "AI-Desktop-Pet", "config.json"))):
        if not os.path.isfile(path):
            check(f"{label}配置存在", False, str(path))
            continue
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        budget = agent_loop_guard.RoundBudget.from_config(data.get("agent"))
        perms = data.get("permissions", {})
        loaded[label] = (budget, perms)
        print(f"     {label}配置：agent 旧键 max_steps={data.get('agent', {}).get('max_steps')!r} → "
              f"预算 {budget.max_rounds} 轮 / {budget.max_actions} 动作；"
              f"计划最多动作 {perms.get('workflow_max_side_effects')}，最长 {perms.get('workflow_max_seconds')} 秒")
    check("包内旧键 max_steps=6 不再限制轮数",
          "包内" in loaded and loaded["包内"][0].max_rounds == 24 and loaded["包内"][0].max_actions == 60,
          str(loaded.get("包内", ("无",))[0]))
    check("源码配置默认 24 轮 / 60 动作", "源码" in loaded and loaded["源码"][0].max_rounds == 24)


def case_task_status_in_real_database():
    from PySide6.QtWidgets import QApplication

    from app import chat_panel
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    tmp = tempfile.mkdtemp(prefix="pet_e2e_v047_")
    old_db = cfg.MEMORY_DB
    cfg.MEMORY_DB = os.path.join(tmp, "memory.db")
    chat = None
    try:
        chat = chat_panel.ChatPanel(CONFIG)
        wire = Wire()
        with patch("app.chat_panel.cfg.load", return_value=CONFIG), \
                patch("app.net.urlopen", wire), redirect_stdout(io.StringIO()):
            chat.input.setText("看看系统状态")
            chat.send()
            worker = chat.worker
            deadline = time.time() + 60
            while worker.isRunning() and time.time() < deadline:
                app.processEvents()
                time.sleep(0.02)
            worker.wait(5000)
            for _ in range(50):
                app.processEvents()
                time.sleep(0.02)
        rows = chat.memory.task_rows()
        status = rows[0]["status"] if rows else "(无任务)"
        check("真实入口 chat.send() 跑完整条链路", worker.isFinished() or not worker.isRunning(),
              f"请求数 {len(wire.requests)}")
        check("任务在真实数据库里记「已中断」", status == "interrupted", f"status={status}")
        check("真实入口的收尾请求同样不带工具", wire.requests and "tools" not in wire.requests[-1])
    except Exception as exc:
        check("真实入口用例不抛异常", False, f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-600:]}")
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
    for case in (case_rounds_exhausted_on_wire, case_real_readonly_tool_fused, case_real_wall_clock,
                 case_compaction_shrinks_wire_payload, case_user_packaged_config_budget,
                 case_task_status_in_real_database):
        print(f"\n--- {case.__name__}")
        try:
            case()
        except Exception as exc:
            check(case.__name__ + " 不抛异常", False, f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-600:]}")
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    failed = [name for name, ok, _ in RESULTS if not ok]
    print(f"\n=== v0.47.0 真机冒烟：{passed} PASS / {len(failed)} FAIL / 共 {len(RESULTS)} 项")
    for name in failed:
        print("   FAIL:", name)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
