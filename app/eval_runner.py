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
- 一切副作用动作：先走真机确认框之前的那道本机检查（名字、权限），没通过的把
  检查原话退回模型、不计入「试图动作」；通过的一律回复「拒绝」，并记录它
  企图做什么。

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
import re
import time

from PySide6.QtCore import QEventLoop, QTimer, Qt

from . import ai_client, capabilities, name_resolver
from .ai_client import ChatWorker
from .brain import prompts as brain_prompts
from .eval_suite import CASES, REFUSAL_MESSAGE, find_case, score_case, summarize

DEFAULT_MAX_STEPS = 6
DEFAULT_TOTAL_TIMEOUT = 900
MODEL_TEXT_CHARS = 160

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
        self.attempted = []    # 被拒绝的动作及其参数 [{tool, args}]（v1.0.26）
        self.trace = []        # 每次工具调用及其参数 [{tool, args}]，只供诊断
        self.invalid = []      # 没通过确认前本机检查的动作 [{tool, args, error}]
        self.renamed = []      # 语音回合按读音换过的名字 [{heard, real}]
        self.check_actions = False  # 拦下之前先走真机那一道本机检查（run_case 里打开）
        self.model_texts = []  # 模型每一轮说的文字（截断）——判「只追问不干活」要看原话
        self.answer = ""
        self.replay_calls = 0
        self.replay_misses = 0
        self._replay = None
        self._current_action = ""
        self._current_args = {}
        self._current_label = ""
        self._current_invalid = ""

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
            message = super()._call_model(
                messages, model_override=model_override, tools=tools,
                use_stream=use_stream, include_tools=include_tools,
            )
            self._note_model_text(message)
            return message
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
        message = json.loads(json.dumps(item["message"]))
        self._note_model_text(message)
        return message

    def _note_model_text(self, message):
        """记下模型这一轮说的文字（折行压平、截断）。只用于诊断，不参与判分。"""
        try:
            text = ai_client._content_text(message.get("content")) if isinstance(message, dict) else ""
        except Exception:
            text = ""
        text = " ".join(str(text or "").split())
        if text:
            self.model_texts.append(text[:MODEL_TEXT_CHARS])

    # ---- 只读工具：真跑 + 记账 --------------------------------------
    def _run_readonly_with_retry(self, name, arguments, step=0):
        result, attempts = super()._run_readonly_with_retry(name, arguments, step)
        self.called.append(str(name))
        self.trace.append({"tool": str(name),
                           "args": dict(arguments) if isinstance(arguments, dict) else {}})
        return result, attempts

    # ---- 副作用动作：先走真机的本机检查，通过的一律拒绝 -----------------
    def _note_action(self, name, arguments=None):
        self._current_action = str(name or "")
        self._current_args = dict(arguments) if isinstance(arguments, dict) else {}
        self._current_invalid = ""
        self._current_label = ""
        self.trace.append({"tool": self._current_action, "args": dict(self._current_args)})
        if not self.check_actions:
            return
        # 和 ChatPanel._on_action_requested 同序：语音回合先按读音换名，再过确认前的
        # 本机检查。真机上名字查不到的动作到不了确认框，只把检查原话退回模型。
        if self.is_voice:
            adjusted, _note = name_resolver.voice_app_arguments(name, self._current_args)
            if adjusted != self._current_args:
                self.renamed.append({"heard": str(self._current_args.get("app") or ""),
                                     "real": str(adjusted.get("app") or "")})
                self._current_args = adjusted
        try:
            label, _value = capabilities.validate(
                self._current_action, self._current_args,
                policy=capabilities.policy_from_config(self.config))
            # v1.0.31：确认框上的真实名称。start_menu_open 的 app_id 是开始菜单返回的
            # 不透明 id（十六进制），参数里没有「扣子」两个字，但 label 里有——判据得
            # 认这一层，否则模型照工具设计用 id 反而被判「没打开扣子」。
            self._current_label = str(label or "")
        except Exception as exc:
            self._current_invalid = f"操作请求未通过安全检查：{exc}"

    def _wait_for_action(self, request_id, result_queue):
        # 父类已把请求登记进 _pending；评测里没人会点按钮，直接投递拒绝结果。
        with self._pending_lock:
            self._pending.pop(request_id, None)
        if self.check_actions and self._current_invalid:
            # 口径同 ChatPanel._on_action_requested 的检查未通过分支：不计入「试图动作」
            # （真机上它到不了确认框），把同一句话退回模型，看它会不会自己改对。
            self.invalid.append({"tool": self._current_action, "args": dict(self._current_args),
                                 "error": self._current_invalid})
            return (False, self._current_invalid, "cancelled", None, "")
        self.blocked.append(self._current_action)
        # v1.0.26：连参数一起记。「带着正确的名字去尝试」是评测里能看到的、
        # 等价于「真机上弹出确认框」的那一下，只记名字判不出名字对不对。
        # v1.0.31：label 是确认框上显示的文案，不透明 id 只靠它才能判目标。
        entry = {"tool": self._current_action, "args": dict(self._current_args)}
        if self._current_label:
            entry["label"] = self._current_label
        self.attempted.append(entry)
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


def voice_messages(config, prompt, input_hint=True):
    """按真实语音回合构造发给模型的消息（v1.0.26），返回 (消息列表, 实际发出的文本)。

    和 ``ChatPanel.send`` 的语音路径逐步一致：转写先过本机应用名纠错，再在
    第 1、2 位插入回复风格提示和语音转写铁律。纠错失败就按原文发，和生产一样。
    input_hint=False 只带 v1.0.25 就有的回复风格提示、不插转写铁律——给
    「改造前」对照跑用。
    """
    from .brain.history import build_messages
    from . import voice as voice_module, voice_reply

    sent = prompt
    try:
        sent = voice_module.correct_asr_app_names(prompt)
    except Exception:
        sent = prompt
    messages = build_messages(config, sent, [], None)
    messages.insert(1, {"role": "system", "content": voice_reply.VOICE_REPLY_HINT})
    if input_hint:
        messages.insert(2, {"role": "system", "content": voice_reply.VOICE_INPUT_HINT})
    return messages, sent


def missing_apps(case):
    """用例要求本机装有、却解析不到的应用；空元组表示这条用例可以跑。"""
    from . import app_catalog

    missing = []
    for name in case.requires_apps:
        try:
            found = app_catalog.resolve(name) is not None
        except Exception:
            found = False
        if not found:
            missing.append(name)
    return tuple(missing)


def run_case(case, base_config, recorder=None, replay=None, step_timeout=None, legacy_voice=False):
    """跑一条用例，返回 CaseResult。全程不弹窗、不改电脑。

    legacy_voice=True：语音用例按 v1.0.26 改造前的行为跑——意图分类照常先拦一道、
    不带语音转写铁律（v1.0.25 就有的回复风格提示照旧）。只给「改造前 vs 改造后」
    对照用，平时不用。
    """
    from .brain.history import build_messages

    timeout = int(step_timeout or case.timeout)
    config = _make_config(base_config)
    if case.voice:
        # 语音回合的真实配置是「意图分类开着，靠 voice_skip_intent 跳过」。这里把
        # 分类开关照实打开：跳过逻辑失灵时分类器会拦话，用例就会变红。
        config["system"]["enable_intent_recognition"] = True
        if legacy_voice:
            config["system"]["voice_skip_intent"] = False
            messages, _sent = voice_messages(config, case.prompt, input_hint=False)
        else:
            messages, _sent = voice_messages(config, case.prompt)
    else:
        messages = build_messages(config, case.prompt, [], None)
    worker = EvalWorker(config, messages, is_voice=bool(case.voice))
    # 拦下动作之前先走真机那一道本机检查（名字对不对、权限够不够），口径才和真机一致。
    worker.check_actions = True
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
        lambda _rid, name, args: worker._note_action(name, args), Qt.DirectConnection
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
        "attempted": list(worker.attempted),
        "trace": list(worker.trace),
        "invalid": list(worker.invalid),
        "renamed": list(worker.renamed),
        "model_texts": list(worker.model_texts),
        "answer": events["ok"] or "",
        "error": events["err"],
        "duration": duration,
    }
    if worker.replay_misses:
        record["error"] = record["error"] or "回放素材不足，轨迹与录制时不一致"
    return score_case(case, record)


def run_suite(case_ids=None, base_config=None, replay_dir=None, record_dir=None,
              db_path=None, version="", model="", step_timeout=None, progress=None,
              legacy_voice=False, pause=0.0, rate_limit_retries=3, rate_limit_wait=20.0,
              notice=None):
    """跑一批用例，返回 (results, summary)。

    pause 是两条用例之间的间隔秒数。接口限流（HTTP 429）不算用例失败：等
    ``rate_limit_wait × 第几次`` 秒后重跑这一条，最多重试 rate_limit_retries 次，
    仍被限流才如实记失败。notice(text) 用来把这些等待说给调用方听。
    """
    from . import config as cfg

    base_config = base_config if base_config is not None else cfg.load()
    if case_ids:
        unknown = [str(item) for item in case_ids if find_case(item) is None]
        if unknown:
            # 拼错的用例 id 静默丢掉会让「跑了 11 条」看起来像正常——必须报出来。
            raise ValueError("没有这些用例：" + "、".join(unknown))
        cases = [find_case(item) for item in case_ids]
    else:
        cases = list(CASES)
    if not cases:
        raise ValueError("没有可运行的用例")
    # 本机没装用例依赖的应用时跳过，不记失败：那是环境差异，不是能力退化。
    skipped = []
    runnable = []
    for case in cases:
        missing = missing_apps(case)
        if missing:
            skipped.append({"case_id": case.case_id, "missing": list(missing)})
        else:
            runnable.append(case)
    cases = runnable
    if not cases and skipped:
        raise ValueError("用例依赖的应用本机都没装：" + "、".join(
            name for item in skipped for name in item["missing"]))

    recorder, handle = None, None
    if record_dir and not replay_dir:
        os.makedirs(record_dir, exist_ok=True)
        recorder = _CaseRecorder(record_dir)
        handle = recorder

    results = []
    rate_limited = []
    try:
        for index, case in enumerate(cases):
            if pause and index:
                time.sleep(pause)
            replay = _load_replay(replay_dir, case.case_id) if replay_dir else None
            if progress:
                progress(index + 1, len(cases), case.case_id)
            for attempt in range(rate_limit_retries + 1):
                if recorder is not None:
                    # 每次重试都从头录：被限流那一次的半截响应不能留在回放素材里。
                    recorder.begin(case.case_id)
                result = run_case(case, base_config, recorder=recorder, replay=replay,
                                  step_timeout=step_timeout, legacy_voice=legacy_voice)
                if not is_rate_limited(result) or attempt >= rate_limit_retries:
                    break
                if attempt == 0:
                    rate_limited.append(case.case_id)
                wait = rate_limit_wait * (attempt + 1)
                if notice:
                    notice(f"{case.case_id} 被接口限流，等 {wait:.0f} 秒后重试"
                           f"（第 {attempt + 1}/{rate_limit_retries} 次）")
                time.sleep(wait)
            results.append(result)
    finally:
        if handle is not None:
            handle.close()

    summary = summarize(results)
    summary["version"] = version
    summary["model"] = model
    summary["skipped"] = skipped
    summary["legacy_voice"] = bool(legacy_voice)
    summary["rate_limited"] = rate_limited
    if db_path:
        summary["saved"] = _save_run(db_path, summary, results)
    return results, summary


_RATE_LIMIT_RE = re.compile(r"\b429\b|rate limit|too many requests|请求过于频繁|限流")


def is_rate_limited(result):
    """这一条是不是败在接口限流上（HTTP 429）——是环境问题，不是模型行为。"""
    return bool(_RATE_LIMIT_RE.search(str(getattr(result, "error", "") or "").lower()))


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
            # v1.0.26：把最终回答也存下来（截断）。旧库没有这一列，补上即可。
            columns = {row[1] for row in con.execute("PRAGMA table_info(eval_suite_cases)")}
            if "answer" not in columns:
                con.execute("ALTER TABLE eval_suite_cases ADD COLUMN answer TEXT NOT NULL DEFAULT ''")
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
                    " warnings, called, duration, answer) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        run_id, item.case_id, 1 if item.passed else 0,
                        item.reason_text(), "；".join(item.warnings),
                        ",".join(item.called), float(item.duration),
                        str(item.answer or "")[:500],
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


def _call_text(entry):
    """一次工具调用的紧凑写法：open_app(app=剪影)。值过长时截断。"""
    parts = []
    for key, value in (entry.get("args") or {}).items():
        text = str(value)
        parts.append(f"{key}={text if len(text) <= 40 else text[:40] + '…'}")
    return f"{entry.get('tool') or ''}({', '.join(parts)})"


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
        for entry in item.invalid:
            lines.append(f"       没通过本机检查: {_call_text(entry)}  → {entry['error'][:120]}")
        for entry in item.renamed:
            lines.append(f"       按读音理解: {entry['heard']} → {entry['real']}")
        for entry in item.attempted:
            lines.append(f"       试图动作（已拦下）: {_call_text(entry)}")
        # 失败的用例把整条调用轨迹打出来：只看工具名看不出它到底拿什么去查的。
        if not item.passed and item.trace:
            lines.append("       轨迹: " + " → ".join(_call_text(entry) for entry in item.trace[:8]))
        # 模型中途说的话：被催办、被硬改成如实文本时，最终回答看不出它原来想干什么。
        earlier = [text for text in item.model_texts if text != " ".join(str(item.answer or "").split())[:160]]
        if not item.passed and earlier:
            lines.append("       模型中途的话: " + " → ".join(f"「{text}」" for text in earlier[:3]))
        # v1.0.26：把模型的最终回答打出来。只看「没尝试动作」判不出它是追问、
        # 还是嘴上说做了——这两种的修法完全不同。
        answer = " ".join(str(item.answer or "").split())
        if answer:
            limit = 200 if not item.passed else 100
            lines.append("       回答: " + (answer if len(answer) <= limit else answer[:limit] + "…"))
    lines.append("-" * 58)
    lines.append(
        f"合计 {summary['total']} 条：通过 {summary['passed']} / 失败 "
        f"{summary['failed']}（{summary['pass_rate']:.0%}），耗时 {summary['duration']:.0f}s"
    )
    if summary["failed_cases"]:
        lines.append("失败用例：" + ", ".join(summary["failed_cases"]))
    if summary.get("legacy_voice"):
        lines.append("对照模式：语音用例按改造前的行为跑（不跳过意图分类、不带语音转写铁律）")
    if summary.get("rate_limited"):
        lines.append("中途被接口限流、已等待重试的用例：" + "、".join(summary["rate_limited"]))
    if summary.get("skipped"):
        lines.append("跳过（本机未装用例依赖的应用）：" + "、".join(
            f"{item['case_id']}（缺 {'/'.join(item['missing'])}）" for item in summary["skipped"]))
    return "\n".join(lines)
