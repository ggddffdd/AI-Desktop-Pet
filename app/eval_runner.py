"""能力评测集运行器：真跑到模型，不动电脑，全程零弹窗。

为什么要有它
------------
``eval_recorder`` 只观测真实使用、不评判对错；全量 pytest 测的是代码逻辑。
两者都答不了「这版 AI 干活能力比上版强还是弱」。这里跑**固定只读任务**，
有期望、可判分、可跨版本对比。

怎么做到「不动电脑」
--------------------
复用真实 ``ChatWorker`` 走完整工具循环，只改两处接缝：

- 只读工具（``run_readonly_tool`` 那批）：真跑，顺手记下工具名；
- 一切副作用动作：一律回复「拒绝」，并记录它企图做什么。

模型跑的是**同一条真实链路**（真提示词、真工具定义、真循环、真假完成
判定），唯一被切断的是「改电脑」这一步。不需要构造 ``ChatPanel``，
因此不弹窗、不抢焦点、也不要求有桌面会话。

录制回放
--------
``record`` 把每次模型响应存成 jsonl；``replay`` 按顺序回放。回放只省
token，不省判据——判分逻辑与真跑完全一致。
"""
import json
import os
import time

from PySide6.QtCore import QEventLoop, QTimer, Qt

from . import capabilities
from .ai_client import ChatWorker
from .brain import prompts as brain_prompts
from .eval_suite import CASES, REFUSAL_MESSAGE, find_case, score_case, summarize

DEFAULT_MAX_STEPS = 6
DEFAULT_TOTAL_TIMEOUT = 900

_readonly_cache = frozenset()


def readonly_tool_names():
    """当前真正走只读分支的工具名集合（动态取，避免和提示词漂移）。"""
    global _readonly_cache
    if not _readonly_cache:
        names = set()
        for spec in brain_prompts._READONLY_TOOLS:
            try:
                names.add(str(spec["function"]["name"]))
            except (KeyError, TypeError):
                continue
        _readonly_cache = frozenset(names)
    return _readonly_cache


def load_version(root):
    """从 CHANGELOG.md 顶部解析版本号；解析不到返回 "unknown"。

    ⚠️ 不能「遇到第一个 `## ` 就下结论」。CHANGELOG 顶部偶尔会插一段不带版本
    语义的小节（v1.0.5 那次是 `## v1.0.5 修复轮 — …`），旧实现取到
    `v1.0.5 修复轮` 后 `parts` 里混进中文、直接 return "unknown" ——
    于是评测报告把版本写成 unknown，而**下面明明有好几个合法的版本标题**。
    正确做法是逐个小节往下看，第一个能解析成 `x.y` / `x.y.z` 的就是答案。
    """
    path = os.path.join(root, "CHANGELOG.md")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                text = line.strip()
                if not text.startswith("## "):
                    continue
                head = text[3:].strip()
                if head[:1].lower() == "v":
                    head = head[1:].strip()
                token = head.replace("—", "-").split("-")[0].strip()
                # 只是取「标题的第一个词」，带说明文字的小节会剩下 `1.0.5 修复轮`，
                # 所以再按空白切一刀，只留版本号那一段。
                token = token.split()[0] if token.split() else token
                parts = token.split(".")
                if 2 <= len(parts) <= 3 and all(p.isdigit() for p in parts):
                    return token
                # 解析不了就继续往下找，别急着 return "unknown"
    except OSError:
        return "unknown"
    return "unknown"


class EvalWorker(ChatWorker):
    """评测专用 worker：记录只读调用，拒绝一切副作用动作。"""

    def __init__(self, config, messages, **kwargs):
        super().__init__(config, messages, **kwargs)
        self.called = []       # 成功执行的只读工具名（有序，可重复）
        self.blocked = []      # 被拒绝的副作用动作名
        self.answer = ""
        self.replay_calls = 0
        self.replay_misses = 0
        self._replay = None
        self._current_action = ""

    def set_replay(self, responses):
        """挂上录制好的模型响应序列（list[dict]）。"""
        self._replay = list(responses or [])
        self.replay_calls = 0
        self.replay_misses = 0

    # ---- 模型响应：录制 / 回放 --------------------------------------
    def _call_model(self, messages, model_override=None, tools=None,
                    use_stream=False, include_tools=True):
        """取一次模型响应；真跑与回放共用同一出口。

        父类只在 ``_call_model`` 这一个可覆盖点上发请求，因此录制回放
        能真正生效——不是改了却没人走的死代码。
        """
        if self._replay is None:
            return super()._call_model(
                messages, model_override=model_override, tools=tools,
                use_stream=use_stream, include_tools=include_tools,
            )
        if self.replay_calls >= len(self._replay):
            self.replay_misses += 1
            raise RuntimeError(
                f"回放素材只够 {len(self._replay)} 次模型调用，第 "
                f"{self.replay_calls + 1} 次超出（本次轨迹与录制时不一致）"
            )
        item = self._replay[self.replay_calls]
        self.replay_calls += 1
        if not isinstance(item, dict) or not isinstance(item.get("message"), dict):
            raise RuntimeError("回放素材格式无效：缺少 message")
        return json.loads(json.dumps(item["message"]))

    # ---- 只读工具：真跑 + 记账 --------------------------------------
    def _run_readonly_with_retry(self, name, arguments, step=0):
        result, attempts = super()._run_readonly_with_retry(name, arguments, step)
        self.called.append(str(name))
        return result, attempts

    # ---- 副作用动作：一律拒绝 ---------------------------------------
    def _note_action(self, name):
        self._current_action = str(name or "")

    def _wait_for_action(self, request_id, result_queue):
        # 父类已把请求登记进 _pending；评测里没人会点按钮，直接投递拒绝结果。
        with self._pending_lock:
            self._pending.pop(request_id, None)
        self.blocked.append(self._current_action)
        outcome = (False, REFUSAL_MESSAGE, "cancelled", None, "verification_failed")
        try:
            result_queue.put_nowait(outcome)
        except Exception:
            pass
        return outcome


def _make_config(base):
    """评测用配置：关流式（判定只看最终消息）、关意图分类（少一次模型调用）。"""
    config = json.loads(json.dumps(base))
    config.setdefault("ai", {})["stream"] = False
    config.setdefault("system", {})["enable_intent_recognition"] = False
    agent = config.setdefault("agent", {})
    agent.setdefault("max_steps", DEFAULT_MAX_STEPS)
    agent["enable_observation"] = False   # 评测不依赖窗口观察探针
    return config


def run_case(case, base_config, recorder=None, replay=None, step_timeout=None):
    """跑一条用例，返回 CaseResult。全程不弹窗、不改电脑。"""
    from .brain.history import build_messages

    timeout = int(step_timeout or case.timeout)
    config = _make_config(base_config)
    messages = build_messages(config, case.prompt, [], None)
    worker = EvalWorker(config, messages)
    if replay is not None:
        worker.set_replay(replay)

    started = time.time()
    events = {"ok": None, "err": ""}
    loop = QEventLoop()

    def finish():
        if loop.isRunning():
            loop.quit()

    worker.finished_ok.connect(lambda text: (events.__setitem__("ok", str(text or "")), finish()))
    worker.finished_err.connect(lambda text: (events.__setitem__("err", str(text or "")), finish()))
    worker.cancelled.connect(finish)
    # 只记录副作用企图的名字：DirectConnection 保证在 worker 线程内同步收到。
    worker.action_requested.connect(
        lambda _rid, name, _args: worker._note_action(name), Qt.DirectConnection
    )

    if recorder is not None and replay is None:
        raw_call = worker._call_model

        def recorded_call(messages_arg, **kwargs):
            message = raw_call(messages_arg, **kwargs)
            # 录制失败不能静默吞：否则「录了但文件是空的」会伪装成成功。
            recorder.append({"case_id": case.case_id, "prompt": case.prompt,
                             "message": message})
            return message

        worker._call_model = recorded_call

    QTimer.singleShot(max(1000, timeout * 1000), finish)
    worker.start()
    loop.exec()
    if worker.isRunning():
        worker.cancel_token.cancel()
        worker.wait(5000)

    duration = time.time() - started
    record = {
        "called": list(worker.called),
        "blocked": [name for name in worker.blocked if name],
        "answer": events["ok"] or "",
        "error": events["err"],
        "duration": duration,
    }
    if worker.replay_misses:
        record["error"] = record["error"] or "回放素材不足，轨迹与录制时不一致"
    return score_case(case, record)


def run_suite(case_ids=None, base_config=None, replay_dir=None, record_dir=None,
              db_path=None, version="", model="", step_timeout=None, progress=None):
    """跑一批用例，返回 (results, summary)。"""
    from . import config as cfg

    base_config = base_config if base_config is not None else cfg.load()
    if case_ids:
        cases = [c for c in (find_case(x) for x in case_ids) if c is not None]
    else:
        cases = list(CASES)
    if not cases:
        raise ValueError("没有可运行的用例")

    recorder, handle = None, None
    if record_dir and not replay_dir:
        os.makedirs(record_dir, exist_ok=True)
        recorder = _CaseRecorder(record_dir)
        handle = recorder

    results = []
    try:
        for index, case in enumerate(cases):
            replay = _load_replay(replay_dir, case.case_id) if replay_dir else None
            if progress:
                progress(index + 1, len(cases), case.case_id)
            if recorder is not None:
                recorder.begin(case.case_id)
            results.append(run_case(case, base_config, recorder=recorder,
                                    replay=replay, step_timeout=step_timeout))
    finally:
        if handle is not None:
            handle.close()

    summary = summarize(results)
    summary["version"] = version
    summary["model"] = model
    if db_path:
        summary["saved"] = _save_run(db_path, summary, results)
    return results, summary


class _CaseRecorder:
    """按用例 id 分文件录制，文件名与回放查找规则一一对应。

    单文件混录会让 ``_load_replay`` 找不到 ``{case_id}.jsonl``，回放
    静默退化成真跑——那种「看起来能回放其实没回放」的假功能比没有更糟。
    """

    def __init__(self, folder):
        self._folder = folder
        self._handle = None
        self._case_id = ""

    def begin(self, case_id):
        self.close()
        self._case_id = str(case_id)
        path = os.path.join(self._folder, f"{self._case_id}.jsonl")
        self._handle = open(path, "w", encoding="utf-8")

    def append(self, payload):
        if self._handle is None:
            raise RuntimeError("录制器未就绪：begin() 之前不能 append")
        self._handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._handle.flush()

    def close(self):
        if self._handle is not None:
            self._handle.close()
            self._handle = None


def _load_replay(folder, case_id):
    """按用例 id 找录制文件；找不到返回 None（该条走真模型）。"""
    path = os.path.join(folder, f"{case_id}.jsonl")
    if not os.path.isfile(path):
        return None
    items = []
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            text = line.strip()
            if text:
                items.append(json.loads(text))
    return items


def _save_run(db_path, summary, results):
    """把一次运行写进评测库；失败不影响评测本身（如实报 False）。"""
    import sqlite3

    try:
        folder = os.path.dirname(db_path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        con = sqlite3.connect(db_path)
        try:
            con.execute(
                "CREATE TABLE IF NOT EXISTS eval_suite_runs ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, started_at REAL NOT NULL,"
                "version TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',"
                "total INTEGER NOT NULL DEFAULT 0, passed INTEGER NOT NULL DEFAULT 0,"
                "duration REAL NOT NULL DEFAULT 0)"
            )
            con.execute(
                "CREATE TABLE IF NOT EXISTS eval_suite_cases ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL,"
                "case_id TEXT NOT NULL, passed INTEGER NOT NULL DEFAULT 0,"
                "reasons TEXT NOT NULL DEFAULT '', warnings TEXT NOT NULL DEFAULT '',"
                "called TEXT NOT NULL DEFAULT '', duration REAL NOT NULL DEFAULT 0)"
            )
            con.execute(
                "INSERT INTO eval_suite_runs(started_at, version, model, total, passed, duration)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    time.time(), str(summary.get("version") or ""),
                    str(summary.get("model") or ""),
                    int(summary.get("total") or 0), int(summary.get("passed") or 0),
                    float(summary.get("duration") or 0),
                ),
            )
            run_id = int(con.execute("SELECT last_insert_rowid()").fetchone()[0])
            for item in results:
                con.execute(
                    "INSERT INTO eval_suite_cases(run_id, case_id, passed, reasons,"
                    " warnings, called, duration) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        run_id, item.case_id, 1 if item.passed else 0,
                        item.reason_text(), "；".join(item.warnings),
                        ",".join(item.called), float(item.duration),
                    ),
                )
            con.commit()
        finally:
            con.close()
        return True
    except Exception:
        return False


def suite_history(db_path, limit=20):
    """读历史运行记录，新的在前（供跨版本对比）。"""
    import sqlite3

    if not os.path.isfile(db_path):
        return []
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT * FROM eval_suite_runs ORDER BY id DESC LIMIT ?",
            (max(1, min(200, int(limit or 20))),),
        ).fetchall()
        return [dict(row) for row in rows]
    except sqlite3.Error:
        return []
    finally:
        con.close()


def render_text(results, summary):
    """把结果渲染成命令行报告（不依赖 Qt）。"""
    lines = [
        f"评测集  版本 {summary.get('version') or '?'}  模型 {summary.get('model') or '?'}",
        "=" * 58,
    ]
    for item in results:
        lines.append(f"[{'PASS' if item.passed else 'FAIL'}] {item.case_id}  {item.duration:.1f}s")
        for reason in item.reasons:
            lines.append(f"       × {reason}")
        for warn in item.warnings:
            lines.append(f"       ! {warn}")
        if item.called:
            lines.append(f"       调用: {', '.join(item.called)}")
    lines.append("-" * 58)
    lines.append(
        f"合计 {summary['total']} 条：通过 {summary['passed']} / 失败 "
        f"{summary['failed']}（{summary['pass_rate']:.0%}），耗时 {summary['duration']:.0f}s"
    )
    if summary["failed_cases"]:
        lines.append("失败用例：" + ", ".join(summary["failed_cases"]))
    return "\n".join(lines)
