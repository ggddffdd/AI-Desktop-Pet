"""事件日志落盘与崩溃续跑判据（v0.88.0）。

改坏必红（每条都对应一个真实会犯的错）：
1. **同步落盘**：append 之后不 close 也能从文件读到——若改成攒够再写、
   或只在 close 时写，崩溃就丢最后几条关键事实，测试立刻红。
2. **崩溃现场**：子进程写两条后被 SIGKILL/强杀，重启读回**一条不少**、
   且被截断的半行能被跳过而不损坏前面的记录。
3. **正常收尾标记**：走完正常路径会落 journal_closed；崩溃则没有——
   续跑据此区分「做完了」和「崩了」，判错会把没做的步骤当完成。
4. **精确续跑**：只凭日志就能算出每步该 skip / reobserve / pending /
   replan，与内存里的 recover() 逐条一致（两边曾经各写一份判定而走样）。
5. **序号接续**：崩溃后重启往同一文件续写，seq 必须接上去而不是从 1 重来，
   否则按 seq 排序的对账会乱。
6. **任务号关联**：日志文件名带 memory.db 的任务号，latest_journal 能凭
   任务号找回最近的运行；任务 12 不能命中任务 123 的日志。
7. **落盘失败不拖垮任务**：目录不可写时降级为纯内存，write_errors 计数，
   任务照常推进（日志是旁路，不是主链路）。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

# v0.88.0：日志目录必须隔离到临时目录。否则跑一次测试就在用户真实的
# %LOCALAPPDATA%\AI-Desktop-Pet\journal 里留下文件（实测留了 17 个
# unknown__*.jsonl 垃圾）。下面每个用例还会把 PET_JOURNAL_DIR 指向自己的
# 临时目录，这里先兜底，防止导入期/漏设的路径写到用户目录。
_ISOLATED_DIR = tempfile.mkdtemp(prefix="pet_journal_import_")
os.environ["PET_JOURNAL_DIR"] = _ISOLATED_DIR

from app import agent_runtime, workflow
from app.action_result import normalize_action_result
from app.agent_runtime import (
    AgentRuntime,
    EventJournal,
    journal_path_for,
    latest_journal,
    recover_advice,
)


def make_plan(steps=None, scope="low_only"):
    steps = steps or [
        {"tool": "open_app", "arguments": {"app": "notepad"}, "value": {"app": "notepad"},
         "label": "打开记事本", "source_index": 1, "depends_on": (), "on_fail": "abort",
         "value_key": "app:notepad", "risk": "normal", "reason": "", "undoable": False},
        {"tool": "append_text_file", "arguments": {"path": "x.txt", "content": "a"},
         "value": {"path": "x.txt", "content": "a"}, "label": "追加", "source_index": 2,
         "depends_on": (1,), "on_fail": "abort", "value_key": "file:x", "risk": "normal",
         "reason": "", "undoable": True},
        {"tool": "open_file", "arguments": {"path": "x.txt"}, "value": {"path": "x.txt"},
         "label": "打开文件", "source_index": 3, "depends_on": (2,), "on_fail": "continue",
         "value_key": "file:x", "risk": "normal", "reason": "", "undoable": False},
    ]
    return workflow.WorkflowPlan(steps, scope, len(steps))


def ok_result(name="open_app", verified=True):
    return normalize_action_result(name, "完成", verified=verified)


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="pet_journal_")
        # 每个用例独立隔离：journal_dir() 会读这个环境变量。
        self._saved_env = os.environ.get("PET_JOURNAL_DIR")
        os.environ["PET_JOURNAL_DIR"] = self.dir
        self.addCleanup(self._restore_env)
        self.addCleanup(shutil.rmtree, self.dir, True)

    def _restore_env(self):
        if self._saved_env is None:
            os.environ.pop("PET_JOURNAL_DIR", None)
        else:
            os.environ["PET_JOURNAL_DIR"] = self._saved_env


class PersistTests(TempDirCase):

    def test_append_is_durable_without_close(self):
        """不 close 也能在文件里读到——这就是「崩溃前最后一条必须落盘」。"""
        path = os.path.join(self.dir, "t.jsonl")
        journal = EventJournal("t", path=path)
        journal.append("claim", source_index=1, idempotency_key="open_app#abc")
        journal.append("verified", source_index=1, verification="verified",
                       execution_status="executed")
        # 故意不 close，模拟进程被强杀
        with open(path, "r", encoding="utf-8") as handle:
            rows = [json.loads(line) for line in handle if line.strip()]
        self.assertEqual([row["kind"] for row in rows], ["claim", "verified"])
        self.assertEqual(rows[0]["payload"]["idempotency_key"], "open_app#abc")

    def test_seq_continues_after_reattach(self):
        """重启后往同一文件续写，seq 接着上一条（不能从 1 重来）。"""
        path = os.path.join(self.dir, "t.jsonl")
        first = EventJournal("t", path=path)
        first.append("claim", source_index=1)
        first.append("verified", source_index=1, verification="verified")
        first.close()

        second = EventJournal("t", path=path)
        event = second.append("claim", source_index=2)
        self.assertEqual(event.seq, 3)
        second.close()
        loaded = EventJournal.load(path)
        self.assertEqual([e["seq"] for e in loaded.events()], [1, 2, 3])

    def test_truncated_tail_line_is_skipped(self):
        """崩溃时最后一行可能只写了一半——跳过它但保留前面全部。"""
        path = os.path.join(self.dir, "t.jsonl")
        journal = EventJournal("t", path=path)
        journal.append("claim", source_index=1)
        journal.append("verified", source_index=1, verification="verified")
        journal.close()
        # 手工追加半行，等价于写盘途中断电
        with open(path, "a", encoding="utf-8") as handle:
            handle.write('{"seq": 3, "kind": "cla')
        loaded = EventJournal.load(path)
        self.assertEqual([e["kind"] for e in loaded.events()], ["claim", "verified"])

    def test_task_id_round_trip_from_filename(self):
        self.assertEqual(EventJournal._task_id_of("/x/42__a1b2c3d4.jsonl"), "42")
        self.assertEqual(EventJournal._task_id_of("C:\\x\\7.jsonl"), "7")

    def test_unwritable_path_degrades_to_memory(self):
        """落盘失败不能让任务挂掉：降级纯内存 + 计 write_errors。"""
        # 指向一个已存在的**文件**当目录 → makedirs 必失败
        blocker = os.path.join(self.dir, "blocker")
        with open(blocker, "w", encoding="utf-8") as handle:
            handle.write("x")
        journal = EventJournal("t")
        self.assertEqual(journal.attach(os.path.join(blocker, "t.jsonl")), "")
        event = journal.append("claim", source_index=1)
        self.assertEqual(event.seq, 1)          # 内存照常
        self.assertEqual(len(journal.events()), 1)
        self.assertGreaterEqual(journal.write_errors, 1)


class DiscoveryTests(TempDirCase):

    def test_latest_journal_matches_exact_task_id(self):
        """任务 12 不能命中任务 123 的日志（前缀匹配必须带分隔符）。"""
        older = journal_path_for("12", "aaaa1111", self.dir)
        newer = journal_path_for("123", "bbbb2222", self.dir)
        for path in (older, newer):
            EventJournal(os.path.basename(path).split("__")[0], path=path).append("plan")
        self.assertEqual(latest_journal("123", self.dir), newer)
        self.assertEqual(latest_journal("12", self.dir), older)
        self.assertEqual(latest_journal("9", self.dir), "")

    def test_latest_returns_most_recent_run(self):
        first = journal_path_for("5", "run1", self.dir)
        second = journal_path_for("5", "run2", self.dir)
        EventJournal("5", path=first).append("plan")
        EventJournal("5", path=second).append("plan")
        os.utime(first, (1_000_000, 1_000_000))     # 明确把第一次运行做旧
        self.assertEqual(latest_journal("5", self.dir), second)

    def test_prune_only_removes_expired_in_folder(self):
        old = journal_path_for("1", "old", self.dir)
        fresh = journal_path_for("2", "fresh", self.dir)
        EventJournal("1", path=old).append("plan")
        EventJournal("2", path=fresh).append("plan")
        os.utime(old, (1_000_000, 1_000_000))
        removed = agent_runtime.prune_journals(self.dir, keep_days=1)
        self.assertEqual(removed, 1)
        self.assertFalse(os.path.exists(old))
        # 新鲜的必须留着——「昨天崩了今天想续跑」全靠它
        self.assertTrue(os.path.exists(fresh))

    def test_prune_never_touches_foreign_jsonl(self):
        """PET_JOURNAL_DIR 能指向任意目录，只按 *.jsonl 通配会误删用户文件。

        判据：不符合「任务号__短号.jsonl」命名的 jsonl 一律不碰，哪怕很旧。
        """
        mine_old = journal_path_for("7", "old", self.dir)
        EventJournal("7", path=mine_old).append("plan")
        # 用户自己的 jsonl（没双下划线），故意也做旧
        foreign = os.path.join(self.dir, "我的笔记.jsonl")
        with open(foreign, "w", encoding="utf-8") as handle:
            handle.write('{"用户数据": true}\n')
        # 别的后缀一律不碰
        other_ext = os.path.join(self.dir, "3__x.json")
        with open(other_ext, "w", encoding="utf-8") as handle:
            handle.write("{}")

        os.utime(mine_old, (1_000_000, 1_000_000))
        os.utime(foreign, (1_000_000, 1_000_000))
        os.utime(other_ext, (1_000_000, 1_000_000))

        removed = agent_runtime.prune_journals(self.dir, keep_days=1)
        self.assertEqual(removed, 1)                    # 只删了我自己那个
        self.assertFalse(os.path.exists(mine_old))
        self.assertTrue(os.path.exists(foreign), "用户自己的 jsonl 被误删了")
        self.assertTrue(os.path.exists(other_ext), "非 .jsonl 文件被误删了")

    def test_prune_keeps_within_retention_window(self):
        """3 天前的留着、10 天前的删掉（默认 7 天保留）。

        时间戳必须相对**当前时刻**算——写死绝对时间戳会随日历漂移，
        写成未来时间就永远不该删，测试会假红/假绿。
        """
        import time as _time

        within = journal_path_for("8", "recent", self.dir)
        expired = journal_path_for("9", "stale", self.dir)
        for path in (within, expired):
            EventJournal(os.path.basename(path).split("__")[0], path=path).append("plan")
        now = _time.time()
        os.utime(within, (now - 3 * 86400, now - 3 * 86400))
        os.utime(expired, (now - 10 * 86400, now - 10 * 86400))

        removed = agent_runtime.prune_journals(self.dir, keep_days=7)
        self.assertEqual(removed, 1)
        self.assertTrue(os.path.exists(within))
        self.assertFalse(os.path.exists(expired))

    def test_prune_survives_missing_directory(self):
        """目录不存在不能抛（启动时可能还没建）。"""
        self.assertEqual(
            agent_runtime.prune_journals(os.path.join(self.dir, "nope"), keep_days=7), 0
        )


class NormalFinishTests(TempDirCase):

    def test_finish_writes_closed_marker(self):
        path = os.path.join(self.dir, "t.jsonl")
        rt = AgentRuntime("run-1", make_plan(), journal=EventJournal("run-1", path=path))
        rt.claim(1)
        rt.complete(1, ok_result(verified=True))
        rt.finish("completed", "")
        rt.close_journal()
        kinds = [e["kind"] for e in EventJournal.load(path).events()]
        self.assertIn("task_end", kinds)
        self.assertEqual(kinds[-1], "journal_closed")

    def test_bind_without_task_id_writes_nothing(self):
        """没有任务号就不落盘——``unknown__*.jsonl`` 续跑永远找不到，
        只会往用户目录堆垃圾（实测堆了 17 个），必须如实返回空串。"""
        rt = AgentRuntime("abcdef0123456789", make_plan())
        try:
            self.assertEqual(rt.bind_task(""), "")
            self.assertEqual(rt.journal.path, "")
            self.assertEqual(
                [p for p in os.listdir(self.dir) if p.endswith(".jsonl")], []
            )
            # 内存里照常有事件，只是没落盘
            self.assertIn("plan", [e["kind"] for e in rt.journal.events()])
        finally:
            rt.close_journal()

    def test_bind_task_uses_task_label_and_short_run_id(self):
        rt = AgentRuntime("abcdef0123456789", make_plan())
        path = rt.bind_task("77")
        try:
            self.assertTrue(os.path.basename(path).startswith("77__abcdef01"))
            self.assertEqual(rt.task_label, "77")
            loaded = EventJournal.load(path)
            kinds = [e["kind"] for e in loaded.events()]
            # 绑定前已经产生的 plan 事件必须补写进文件，否则续跑少了对账基准
            self.assertIn("plan", kinds)
            self.assertIn("run_attach", kinds)
            attach = loaded.of_kind("run_attach")[0]
            self.assertEqual(attach["payload"]["task_label"], "77")
            self.assertEqual(attach["payload"]["run_id"], "abcdef0123456789")
        finally:
            rt.close_journal()
            if os.path.exists(path):
                os.remove(path)


class CrashRecoveryTests(TempDirCase):
    """真崩溃：子进程写日志写到一半被强杀，父进程重启读回。"""

    def test_killed_process_keeps_every_flushed_event(self):
        path = os.path.join(self.dir, "crash.jsonl")
        script = textwrap.dedent("""
            import os, sys
            sys.path.insert(0, %r)
            from app.agent_runtime import EventJournal
            journal = EventJournal("crash", path=%r)
            journal.append("plan", steps=3)
            journal.append("claim", source_index=1, idempotency_key="open_app#dead")
            print("ready", flush=True)
            os.kill(os.getpid(), 9)
        """) % (os.path.dirname(os.path.dirname(os.path.abspath(__file__))), path)
        proc = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, timeout=60
        )
        self.assertNotEqual(proc.returncode, 0, "子进程应当被强杀")
        events = EventJournal.load(path).events()
        self.assertEqual([e["kind"] for e in events], ["plan", "claim"])
        # 崩了 → 没有 journal_closed，续跑必须能看出「没正常收尾」
        self.assertNotIn("journal_closed", [e["kind"] for e in events])

    def test_recover_advice_needs_no_memory_state(self):
        """只凭日志算出建议——这正是崩溃后唯一还剩的东西。"""
        path = os.path.join(self.dir, "t.jsonl")
        rt = AgentRuntime("run", make_plan(), journal=EventJournal("run", path=path))
        rt.claim(1)
        rt.complete(1, ok_result(verified=True))
        rt.claim(2)                        # 认领后崩溃：第 2 步结果不明
        rt.journal.close()

        # 全新进程视角：不碰 rt 的任何内存字典
        events = EventJournal.load(path).events()
        advice = {s["source_index"]: s["action"]
                  for s in recover_advice(make_plan().steps, events)}
        self.assertEqual(advice[1], "skip")        # 已验证 → 跳过
        self.assertEqual(advice[2], "reobserve")   # 认领未完成 → 先核对
        self.assertEqual(advice[3], "pending")     # 没动过 → 可以执行

    def test_recover_matches_memory_path(self):
        """日志重建与内存 recover() 必须逐条一致（两边走样就会重放副作用）。"""
        path = os.path.join(self.dir, "t.jsonl")
        rt = AgentRuntime("run", make_plan(), journal=EventJournal("run", path=path))
        rt.claim(1)
        rt.complete(1, ok_result(verified=True))
        rt.claim(2)
        rt.complete(2, ok_result(verified=False))
        from_memory = rt.recover()["steps"]
        from_log = recover_advice(make_plan().steps, EventJournal.load(path).events())
        self.assertEqual(from_memory, from_log)

    def test_failed_before_execution_is_pending_not_replay(self):
        """执行前就失败（用户拒绝）→ pending，可重新执行；
        已执行但没验证 → reobserve，绝不重放。"""
        events = [
            {"kind": "claim", "payload": {"source_index": 1, "idempotency_key": "k1"}},
            {"kind": "result", "payload": {"source_index": 1, "execution_status": "failed",
                                           "verification": "failed"}},
            {"kind": "claim", "payload": {"source_index": 2, "idempotency_key": "k2"}},
            {"kind": "result", "payload": {"source_index": 2, "execution_status": "executed",
                                           "verification": "unverifiable"}},
        ]
        advice = {s["source_index"]: s["action"]
                  for s in recover_advice(make_plan().steps, events)}
        self.assertEqual(advice[1], "pending")
        self.assertEqual(advice[2], "reobserve")

    def test_reobserved_met_skips_and_not_met_replans(self):
        events = [
            {"kind": "reobserved", "payload": {"source_index": 1, "verdict": "met"}},
            {"kind": "reobserved", "payload": {"source_index": 2, "verdict": "not_met"}},
            {"kind": "reobserved", "payload": {"source_index": 3, "verdict": "unknown"}},
        ]
        advice = {s["source_index"]: s["action"]
                  for s in recover_advice(make_plan().steps, events)}
        self.assertEqual(advice[1], "skip")
        self.assertEqual(advice[2], "replan")
        self.assertEqual(advice[3], "pending")

    def test_skip_requires_verification_field_not_kind(self):
        """v0.88.1 钉子：判定按 payload 里的 ``verification`` == "verified"，
        不是「kind 叫 verified 就算数」。

        写这条是因为真踩了：包内验证脚本伪造了一条 ``{"kind": "verified"}``
        却没带 verification 字段，结果被判成 reobserve。若有人为了「简化」
        改成只看 kind，这条测试立刻红——而生产侧的 ActionResult 必须填
        verification 才能判成功，改坏就会把已完成的步骤当没做而重放。
        """
        only_kind = [
            {"kind": "claim", "payload": {"source_index": 1}},
            {"kind": "verified", "payload": {"source_index": 1}},   # 缺 verification
        ]
        advice = {s["source_index"]: s["action"]
                  for s in recover_advice(make_plan().steps, only_kind)}
        self.assertEqual(advice[1], "reobserve",
                         "没有 verification=verified 就不能判 skip")

        with_field = [
            {"kind": "claim", "payload": {"source_index": 1}},
            {"kind": "verified",
             "payload": {"source_index": 1, "verification": "verified"}},
        ]
        advice = {s["source_index"]: s["action"]
                  for s in recover_advice(make_plan().steps, with_field)}
        self.assertEqual(advice[1], "skip",
                         "带 verification=verified 必须判 skip")

    def test_claim_carries_tool_name_for_rebuilt_steps(self):
        """计划体读不到（plan_json 为空）时，recover_advice 按事件里出现过的
        步骤号重建 steps，工具名从 claim 事件的 payload.tool 尽力取，
        idempotency_key 从 claim 事件回填。

        没有这一步，「缺计划」的崩溃现场就只能报「第 2 步该核对」而说不出
        是哪一步、也没法用 key 做幂等兜底——用户看不懂，模型也没法接着做。
        """
        events = [
            {"kind": "claim",
             "payload": {"source_index": 2, "tool": "file_append",
                         "idempotency_key": "file_append#b"}},
        ]
        advice = recover_advice([], events)
        self.assertEqual(len(advice), 1)
        self.assertEqual(advice[0]["source_index"], 2)
        self.assertEqual(advice[0]["tool"], "file_append",
                         "claim 的 tool 名必须回填到重建的 step 上")
        self.assertEqual(advice[0]["idempotency_key"], "file_append#b",
                         "claim 的幂等键必须回填，续跑才能用它兜底去重")
        self.assertEqual(advice[0]["action"], "reobserve")


class ResumePromptTests(TempDirCase):

    def _runtime(self, task_id="31"):
        path = journal_path_for(task_id, "run", self.dir)
        rt = AgentRuntime("run", make_plan(), journal=EventJournal("run", path=path))
        return rt, path

    def test_prompt_contains_journal_reconciliation(self):
        from app import task_resume
        rt, path = self._runtime()
        rt.claim(1)
        rt.complete(1, ok_result(verified=True))
        rt.claim(2)
        rt.journal.close()

        plan = {"title": "写文件", "steps": [
            {"tool": s["tool"], "label": s["label"], "source_index": s["source_index"]}
            for s in make_plan().steps
        ]}
        advice = task_resume.load_journal_advice("31", plan, journal_path=path)
        self.assertEqual(len(advice["steps"]), 3)
        self.assertTrue(advice["crashed"], "没有 journal_closed 必须判为崩溃")

        text = task_resume.format_journal_advice(advice, plan)
        self.assertIn("事件日志对账", text)
        self.assertIn("不要重放", text)
        self.assertIn("没有正常收尾", text)
        squashed = "".join(text.split())
        self.assertIn("第1步打开记事本：已完成并核对过，不要重放".replace(" ", ""), squashed)

    def test_prompt_without_journal_says_so_honestly(self):
        from app import task_resume
        advice = task_resume.load_journal_advice("999", {"steps": []},
                                                 journal_path=os.path.join(self.dir, "none"))
        self.assertEqual(advice["steps"], [])
        self.assertTrue(advice["reason"])
        self.assertEqual(task_resume.format_journal_advice(advice, {}), "")

    def test_normal_finish_is_not_reported_as_crash(self):
        from app import task_resume
        rt, path = self._runtime("32")
        rt.claim(1)
        rt.complete(1, ok_result(verified=True))
        rt.finish("completed", "")
        rt.close_journal()
        advice = task_resume.load_journal_advice("32", {}, journal_path=path)
        self.assertFalse(advice["crashed"])
        text = task_resume.format_journal_advice(advice, {})
        self.assertNotIn("没有正常收尾", text)

    def test_build_resume_prompt_accepts_advice(self):
        from app import task_resume
        rt, path = self._runtime("33")
        rt.claim(1)
        rt.complete(1, ok_result(verified=True))
        rt.journal.close()
        advice = task_resume.load_journal_advice("33", {}, journal_path=path)
        text = task_resume.build_resume_prompt(
            {"id": 33, "goal": "把数据写进表格"}, [], {}, journal_advice=advice
        )
        self.assertIn("把数据写进表格", text)
        self.assertIn("事件日志对账", text)
        self.assertLessEqual(len(text), task_resume.MAX_RESUME_PROMPT_CHARS)


if __name__ == "__main__":
    unittest.main()
