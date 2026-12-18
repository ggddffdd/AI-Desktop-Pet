"""本地会话记忆：SQLite 持久化对话、长期事实和操作审计。

设计原则：
- 只存本机，不额外发送到第三方；数据库在 %LOCALAPPDATA%\\AI-Desktop-Pet\\memory.db。
- 写操作全部走同一把锁，避免 UI 线程和后台线程同时写坏数据库。
- 记忆是辅助，不是权限来源：这里存的内容不会扩大任何工具/动作的授权范围。
"""
import json
import os
import re
import sqlite3
import threading
import time

from . import config as cfg

# v0.68.0 历史对话召回（RAG 方案A）：FTS5 全文索引，trigram 分词（实测对中文
# 4 字片段可命中，unicode61 对中文几乎全不命中——中文必须用 trigram）。
# message_id/role 作为 UNINDEXED 列随行存储，召回时 JOIN messages 拿 session/meta。
_FTS_TABLE = "message_fts"

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    meta TEXT,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);
CREATE TABLE IF NOT EXISTS facts (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at REAL NOT NULL,
    confidence TEXT NOT NULL DEFAULT 'confirmed'
);
CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    root_path TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    last_file TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS session_summaries (
    session_id INTEGER PRIMARY KEY,
    summary TEXT NOT NULL DEFAULT '',
    until_id INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    approved INTEGER NOT NULL DEFAULT 0,
    result TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_audit_time ON audit(created_at);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    goal TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    plan_title TEXT NOT NULL DEFAULT '',
    planned_steps INTEGER NOT NULL DEFAULT 0,
    progress_step INTEGER NOT NULL DEFAULT 0,
    progress_total INTEGER NOT NULL DEFAULT 0,
    progress_label TEXT NOT NULL DEFAULT '',
    plan_json TEXT NOT NULL DEFAULT '',
    resume_count INTEGER NOT NULL DEFAULT 0,
    resume_choice TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status, id);
CREATE TABLE IF NOT EXISTS task_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    approved INTEGER NOT NULL DEFAULT 0,
    result TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    plan_step INTEGER NOT NULL DEFAULT 0,
    agent_id TEXT NOT NULL DEFAULT '',
    exit_code INTEGER,
    receipt TEXT NOT NULL DEFAULT '',
    args_key TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_actions_task ON task_actions(task_id, id);
-- 后台任务队列：只存「到点要提醒/续跑什么」，不存任何自动执行的权限。
-- schedule_value: once=epoch 秒 / daily=HH:MM / interval=秒数。
CREATE TABLE IF NOT EXISTS scheduled_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    goal TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    schedule_kind TEXT NOT NULL,
    schedule_value TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'notify',
    task_id INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    last_fired_slot TEXT NOT NULL DEFAULT '',
    last_fired_at REAL NOT NULL DEFAULT 0,
    last_fire_status TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_scheduled_status ON scheduled_tasks(status, id);
CREATE TABLE IF NOT EXISTS eval_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL UNIQUE,
    tier TEXT NOT NULL DEFAULT 'L0',
    ui_mode TEXT NOT NULL DEFAULT '',
    permissions_json TEXT NOT NULL DEFAULT '',
    confirm_count INTEGER NOT NULL DEFAULT 0,
    plan_confirm_count INTEGER NOT NULL DEFAULT 0,
    safety_count INTEGER NOT NULL DEFAULT 0,
    manual_remedy_count INTEGER NOT NULL DEFAULT 0,
    action_count INTEGER NOT NULL DEFAULT 0,
    duration REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_eval_runs_tier ON eval_runs(tier, id);
-- v1.0.30：活动时间线。只记前台窗口的进程名和标题，用于「我今天都在干什么」。
-- 用户空闲时不采样；同一窗口只延长 ended_at；保留天数可配置（默认 7 天）。
CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    process TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    started_at REAL NOT NULL,
    ended_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_activity_time ON activity(started_at);
"""
# FTS5 虚拟表不能放进上面的 executescript 主 SCHEMA（老库升级时 executescript 会
# 整体执行，FTS 若不可用会连带失败），单独建、独立 try/except 静默降级。
_FTS_DDL = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS " + _FTS_TABLE +
    " USING fts5(content, message_id UNINDEXED, role UNINDEXED, tokenize='trigram')"
)

# 召回查询清洗：只留单词字符（含 CJK），去标点/空白；trigram 要求每 token ≥3 字符，
# 核心长度 <3 直接返回空（短查询无召回意义，也避免 FTS 语法注入面）。
_RECALL_CLEAN_RE = re.compile(r"[^\w]+", re.UNICODE)
_RECALL_TRIGRAM_LEN = 3
_RECALL_MAX_TRIGRAMS = 12
_RECALL_ITEM_CHARS = 160
# v1.0.16 召回质量门槛：一条候选必须覆盖查询至少这个比例的三字片段才算相关。
# 用真实库（679 条消息/50 会话）量化定档，不是拍脑袋：51 条候选的覆盖率分布为
# 0.1→18 条、0.2→5 条、0.3→10 条、0.4→7 条、0.5→4 条、0.6→6 条、1.0→1 条。
# 0.4 是清晰分界——保留的全是真相关（「打开扣子」→"打开扣子。"），丢掉的是
# 「是什么」「怎么样」这类通用片段造成的误召回。**宁可少召回，不可喂假记忆。**
_RECALL_MIN_COVERAGE = 0.4


def _recall_trigrams(text):
    """把查询文本清洗成三字片段列表（去重，最多 _RECALL_MAX_TRIGRAMS 个）。"""
    if not isinstance(text, str) or not text.strip():
        return []
    cleaned = _RECALL_CLEAN_RE.sub(" ", text).strip()
    if len(cleaned) < _RECALL_TRIGRAM_LEN:
        return []
    core = cleaned.replace(" ", "")
    if len(core) < _RECALL_TRIGRAM_LEN:
        return []
    tokens, seen = [], set()
    for i in range(len(core) - _RECALL_TRIGRAM_LEN + 1):
        tok = core[i:i + _RECALL_TRIGRAM_LEN]
        if tok not in seen:
            seen.add(tok)
            tokens.append(tok)
    return tokens[:_RECALL_MAX_TRIGRAMS]

TASK_STATUSES = {"running", "completed", "incomplete", "failed", "cancelled", "interrupted"}

# v0.48.0：可以点「继续任务」的状态。已完成的不能续跑（要再做请重新发起）。
# 续跑不放宽任何权限：每个动作照常确认，已执行过的动作不重放。
RESUMABLE_STATUSES = frozenset({"interrupted", "cancelled", "failed", "incomplete"})


class MemoryStore:
    """One SQLite-backed store shared by the chat panel and the action gate."""

    def __init__(self, path=None):
        self.path = path or cfg.memory_db_path()
        folder = os.path.dirname(self.path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()
        self._init_fts()
        self.session_id = self._latest_or_new_session()

    def _init_fts(self):
        """建 FTS5 表并按 message_id 差集回填；FTS 不可用时置 _fts_ok=False 静默降级。

        v0.76.0 自愈：不再只当表为空（cnt==0）才回填——改用差集回填，FTS 中途
        翻 False 后重启能恢复（_fts_ok 每次启动都从 False 重试，成功即恢复）。

        FTS 只是召回的辅助索引，绝不阻塞主流程（聊天/审计不依赖它）。
        """
        self._fts_ok = False
        try:
            with self._lock:
                self._conn.execute(_FTS_DDL)
                self._backfill_fts()
                self._fts_ok = True
        except Exception:
            self._fts_ok = False

    def _backfill_fts(self):
        """把 messages 里 FTS 缺失的 id 差集回填（幂等，覆盖三种情况）：
        老库首启（FTS 空，全量补）、FTS 中途翻 False 后重启（补缺失的增量）、
        已全量且一致（NOT EXISTS 全空，无操作）。
        """
        self._conn.execute(
            "INSERT INTO " + _FTS_TABLE + "(content, message_id, role) "
            "SELECT m.content, m.id, m.role FROM messages m "
            "WHERE NOT EXISTS (SELECT 1 FROM " + _FTS_TABLE + " f "
            "WHERE f.message_id = m.id)"
        )
        self._conn.commit()

    def _init_schema(self):
        with self._lock:
            self._conn.executescript(SCHEMA)
            # Existing installations predate the progress columns; add them
            # in place so task history does not need to be dropped.
            columns = {
                str(row[1]) for row in self._conn.execute("PRAGMA table_info(tasks)")
            }
            for name, ddl in (
                ("progress_step", "INTEGER NOT NULL DEFAULT 0"),
                ("progress_total", "INTEGER NOT NULL DEFAULT 0"),
                ("progress_label", "TEXT NOT NULL DEFAULT ''"),
                ("plan_json", "TEXT NOT NULL DEFAULT ''"),
                ("resume_count", "INTEGER NOT NULL DEFAULT 0"),
                ("resume_choice", "TEXT NOT NULL DEFAULT ''"),
                ("project", "TEXT NOT NULL DEFAULT ''"),
            ):
                if name not in columns:
                    self._conn.execute(f"ALTER TABLE tasks ADD COLUMN {name} {ddl}")
            action_columns = {
                str(row[1])
                for row in self._conn.execute("PRAGMA table_info(task_actions)")
            }
            if "status" not in action_columns:
                self._conn.execute(
                    "ALTER TABLE task_actions ADD COLUMN status TEXT NOT NULL DEFAULT ''"
                )
            if "plan_step" not in action_columns:
                self._conn.execute(
                    "ALTER TABLE task_actions ADD COLUMN plan_step INTEGER NOT NULL DEFAULT 0"
                )
            # G3（v0.24.0）：派单结构化回执账本。派给谁/退出码独立成列便于查询，
            # receipt 存 JSON 摘要（stdout 摘要/谁派的/叫停/超时）。旧库平滑迁移，
            # 非派单动作三列保持默认（agent_id=''、exit_code=NULL、receipt=''）。
            if "agent_id" not in action_columns:
                self._conn.execute(
                    "ALTER TABLE task_actions ADD COLUMN agent_id TEXT NOT NULL DEFAULT ''"
                )
            if "exit_code" not in action_columns:
                self._conn.execute(
                    "ALTER TABLE task_actions ADD COLUMN exit_code INTEGER"
                )
            if "receipt" not in action_columns:
                self._conn.execute(
                    "ALTER TABLE task_actions ADD COLUMN receipt TEXT NOT NULL DEFAULT ''"
                )
            # v0.48.0（自检 B14）：动作行记「参数指纹」，续跑按「工具 + 参数」封禁。
            # 旧行没有指纹（空串），续跑时仍按工具名拦。
            if "args_key" not in action_columns:
                self._conn.execute(
                    "ALTER TABLE task_actions ADD COLUMN args_key TEXT NOT NULL DEFAULT ''"
                )
            # v1.0.7：facts 加置信度。老库已有的事实全部视为 confirmed（用户此前
            # 明确要求保存的，本来就该继续信）；DEFAULT 'confirmed' 让 ALTER 加列时
            # 老行自动落这个值，不需要再 UPDATE 一遍。
            fact_columns = {
                str(row[1]) for row in self._conn.execute("PRAGMA table_info(facts)")
            }
            if "confidence" not in fact_columns:
                self._conn.execute(
                    "ALTER TABLE facts ADD COLUMN confidence TEXT NOT NULL "
                    "DEFAULT 'confirmed'"
                )
            self._conn.commit()

    def _latest_or_new_session(self):
        with self._lock:
            row = self._conn.execute(
                "SELECT id FROM sessions ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
            if row is not None:
                return int(row["id"])
        return self.start_new_session()

    def start_new_session(self, title=""):
        now = time.time()
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO sessions(title, created_at, updated_at) VALUES (?, ?, ?)",
                (str(title or "")[:200], now, now),
            )
            self._conn.commit()
            self.session_id = int(cursor.lastrowid)
            return self.session_id

    def add_message(self, role, content, meta=None):
        role = str(role or "")
        content = str(content or "")
        if role not in ("user", "assistant", "system"):
            raise ValueError("不支持的消息角色")
        now = time.time()
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO messages(session_id, role, content, meta, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (self.session_id, role, content, meta, now),
            )
            self._conn.execute(
                "UPDATE sessions SET updated_at=? WHERE id=?",
                (now, self.session_id),
            )
            # v0.68.0：同步进 FTS 索引供历史召回；FTS 不可用则跳过（不阻塞）。
            if getattr(self, "_fts_ok", False):
                try:
                    self._conn.execute(
                        "INSERT INTO " + _FTS_TABLE + "(content, message_id, role) "
                        "VALUES (?, ?, ?)",
                        (content, int(cursor.lastrowid), role),
                    )
                except Exception:
                    self._fts_ok = False
            self._conn.commit()
            return int(cursor.lastrowid)

    def recent_messages(self, limit=40, after_id=None):
        limit = max(1, min(200, int(limit)))
        query = "SELECT id, role, content FROM messages WHERE session_id=? "
        params = [self.session_id]
        if after_id is not None:
            query += "AND id>? "
            params.append(int(after_id))
        query += "ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [
            {
                "id": int(row["id"]),
                "role": str(row["role"]),
                "content": str(row["content"]),
            }
            for row in reversed(rows)
            if row["role"] in ("user", "assistant")
        ]

    def last_message_at(self):
        """当前会话最近一条消息的 created_at；没有消息返回 0.0。

        v1.0.33：只给「旧对话边界」判久隔用（见 brain.history.stale_gap_notice）。
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT created_at FROM messages WHERE session_id=? "
                "ORDER BY id DESC LIMIT 1",
                (self.session_id,),
            ).fetchone()
        try:
            return float(row["created_at"]) if row is not None else 0.0
        except (TypeError, ValueError):
            return 0.0

    def message_count(self):
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM messages WHERE session_id=?",
                (self.session_id,),
            ).fetchone()
        return int(row["n"]) if row else 0

    def prune_messages(self, keep=2000):
        """Keep the newest ``keep`` messages for the current session.

        v0.76.0：补两件事——
        ① FTS 删除同步：剪掉的消息同步从 FTS 索引删除（否则 FTS 留下孤儿
           message_id，召回 JOIN messages 时查不到但索引仍膨胀）。
        ② 摘要覆盖检查：若剪掉的消息里有尚未被摘要概括的（cutoff > until_id，
           即 until_id 的消息本身被剪、且摘要没覆盖到被剪区间），摘要作废，
           清掉让下次重新概括，不丢信息。
        """
        keep = max(100, int(keep))
        with self._lock:
            rows = self._conn.execute(
                "SELECT id FROM messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
                (self.session_id, keep),
            ).fetchall()
            if len(rows) < keep:
                return
            cutoff = int(rows[-1]["id"])
            old_ids = [
                int(r["id"])
                for r in self._conn.execute(
                    "SELECT id FROM messages WHERE session_id=? AND id<?",
                    (self.session_id, cutoff),
                ).fetchall()
            ]
            # ① FTS 删除同步：先删 FTS（此时 messages 还在，子查询/IN 集有效），再删 messages
            if old_ids and getattr(self, "_fts_ok", False):
                try:
                    self._delete_fts_ids(old_ids)
                except Exception:
                    self._fts_ok = False
            self._conn.execute(
                "DELETE FROM messages WHERE session_id=? AND id<?",
                (self.session_id, cutoff),
            )
            # ② 摘要覆盖检查
            self._check_summary_coverage(cutoff)
            self._conn.commit()

    def _delete_fts_ids(self, ids):
        """按 message_id 批量删 FTS 条目（分批避免 IN 子句过长）。"""
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            self._conn.execute(
                "DELETE FROM " + _FTS_TABLE + " WHERE message_id IN (" + marks + ")",
                chunk,
            )

    def _check_summary_coverage(self, cutoff):
        """摘要覆盖检查：若摘要声称覆盖到 until_id，但 until_id < cutoff（剪掉的
        消息里有未被概括的），摘要已失效，清掉让下次重新概括。"""
        row = self._conn.execute(
            "SELECT until_id FROM session_summaries WHERE session_id=?",
            (self.session_id,),
        ).fetchone()
        if row is None:
            return
        until_id = int(row["until_id"] or 0)
        if until_id > 0 and until_id < cutoff:
            self._conn.execute(
                "DELETE FROM session_summaries WHERE session_id=?",
                (self.session_id,),
            )

    # ---------- rolling summary ----------
    def get_summary(self):
        with self._lock:
            row = self._conn.execute(
                "SELECT summary, until_id FROM session_summaries WHERE session_id=?",
                (self.session_id,),
            ).fetchone()
        if row is None:
            return {"summary": "", "until_id": 0}
        return {"summary": str(row["summary"] or ""), "until_id": int(row["until_id"] or 0)}

    def set_summary(self, summary, until_id):
        summary = str(summary or "").strip()[:4000]
        until_id = max(0, int(until_id or 0))
        with self._lock:
            self._conn.execute(
                "INSERT INTO session_summaries(session_id, summary, until_id, updated_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(session_id) DO UPDATE SET "
                "summary=excluded.summary, until_id=excluded.until_id, updated_at=excluded.updated_at",
                (self.session_id, summary, until_id, time.time()),
            )
            self._conn.commit()

    def clear_summary(self):
        with self._lock:
            self._conn.execute(
                "DELETE FROM session_summaries WHERE session_id=?", (self.session_id,)
            )
            self._conn.commit()

    def summary_candidates(self, keep_recent=12, max_messages=60):
        """Return older unsummarized messages and the last id to cover."""
        keep_recent = max(1, min(80, int(keep_recent)))
        max_messages = max(1, min(200, int(max_messages)))
        current = self.get_summary()
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, role, content FROM messages WHERE session_id=? AND id>? "
                "AND role IN ('user','assistant') ORDER BY id ASC LIMIT ?",
                (self.session_id, current["until_id"], max_messages + keep_recent),
            ).fetchall()
        items = [
            {
                "id": int(row["id"]),
                "role": str(row["role"]),
                "content": str(row["content"]),
            }
            for row in rows
        ]
        if len(items) <= keep_recent:
            return []
        candidates = items[:-keep_recent][:max_messages]
        return candidates

    def fact_rows(self):
        with self._lock:
            # v0.73.0：补确定性 tiebreak。set_fact 在极短循环里连插多条时
            # time.time() 会碰撞，仅按 updated_at DESC 排序不稳定，导致「最新
            # 一条优先完整展示」不被保证；facts 是带 rowid 的普通表，补 rowid DESC
            # 让同时间戳下按「后插入者优先」，与「最新优先」语义一致。
            rows = self._conn.execute(
                "SELECT key, value, updated_at, confidence FROM facts "
                "ORDER BY updated_at DESC, rowid DESC LIMIT 100"
            ).fetchall()
        return [dict(row) for row in rows]

    def clear_facts(self):
        with self._lock:
            self._conn.execute("DELETE FROM facts")
            self._conn.commit()

    def set_fact(self, key, value, confidence="confirmed"):
        """保存一条长期记忆，返回当前总条数（调用方据此判断是否该提示「记忆较多」）。

        v0.70.0：facts 表本身上限 100 条（get_facts 的 LIMIT），注入上下文时
        超预算还会「仅列主题」——条数越多，被完整展开的比例越低。接近上限时
        让用户知情，比静默增长到某天突然发现「怎么有些记忆看不到完整内容了」
        更负责。

        v1.0.7 新增 `confidence`：
        - `confirmed`（默认）：用户明确要求保存的，正常注入。
        - `candidate`：模型主动识别出的稳定偏好，**未经用户确认**。这类只在
          用户问到相关话题时才出现在注入里，且明确标注「未确认」，避免把一句
          临时说法永久写进上下文（见 format_facts 的候选段）。

        默认值是 confirmed，所以老调用点（含记忆面板手动添加）行为完全不变。
        """
        key = str(key or "").strip()[:120]
        value = str(value or "").strip()[:2000]
        if not key or not value:
            raise ValueError("长期记忆的键和值都不能为空")
        mark = "candidate" if str(confidence or "").strip() == "candidate" else "confirmed"
        with self._lock:
            self._conn.execute(
                "INSERT INTO facts(key, value, updated_at, confidence) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                "updated_at=excluded.updated_at, confidence=excluded.confidence",
                (key, value, time.time(), mark),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT COUNT(*) AS n FROM facts").fetchone()
        return int(row["n"]) if row is not None else 0

    def confirm_fact(self, key):
        """把一条候选记忆升级为「已确认」，返回是否真的改动了一行。

        v1.0.7：模型主动存的偏好默认是 candidate，注入时带「未确认」标记。
        用户确认后调这个（记忆面板也会用），此后按正常记忆注入。
        """
        key = str(key or "").strip()[:120]
        if not key:
            return False
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE facts SET confidence='confirmed' "
                "WHERE key=? AND confidence<>'confirmed'",
                (key,),
            )
            self._conn.commit()
            return bool(cursor.rowcount)

    def get_candidate_facts(self, limit=20):
        """只取「候选」记忆（未经用户确认）。v1.0.7，供 format_facts 带标记注入。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT key, value FROM facts WHERE confidence='candidate' "
                "ORDER BY updated_at DESC, rowid DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        return {str(row["key"]): str(row["value"]) for row in rows}

    def get_facts(self):
        with self._lock:
            # v0.73.0：确定性 tiebreak，见 fact_rows 同款注释（时间戳碰撞时
            # 按后插入者优先，保证「最新优先」稳定）。
            # v1.0.7：只返回 confirmed。候选记忆走 get_candidate_facts 单独注入，
            # 不混进「用户明确要求保存的」这一档，免得两句临时话被当成长期偏好。
            rows = self._conn.execute(
                "SELECT key, value FROM facts WHERE confidence='confirmed' "
                "ORDER BY updated_at DESC, rowid DESC LIMIT 100"
            ).fetchall()
        return {str(row["key"]): str(row["value"]) for row in rows}

    def get_fact(self, key):
        """按 key 精确查询单条长期记忆的完整内容。

        v0.70.0：配合 format_facts 的「超预算只列主题」——主题列表给的就是
        精确 key 名，查询不做模糊匹配，找不到如实返回 None（不是「没有这个
        偏好」，可能只是 key 记错了，调用方应如实转述，不要替用户编一个）。
        """
        key = str(key or "").strip()[:120]
        if not key:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM facts WHERE key=?", (key,)
            ).fetchone()
        return str(row["value"]) if row is not None else None

    def similar_fact_keys(self, key, max_hits=3):
        """get_fact 查不到时，找「一字之差（同音）」的近似 key 候选（v0.76.0）。

        复用 v0.71 基建 _pinyin_of（lazy_pinyin 无声调，v0.90.0 挪到无 Qt 的
        text_utils）：候选与查询长度相同、恰好一个字符不同、且该字符拼音相同
        （中文同音错别字，如「称呼」vs「称户」）才算命中，避免拼音相同但多字
        差异的误配。非中文 pypinyin 原样返回，因此「大小写记错」（Name/name）
        也会被捕捉。

        FTS 不可用/拼音库缺失/任何异常都返回空列表（锦上添花，绝不阻塞主流程）。
        """
        key = str(key or "").strip()[:120]
        if len(key) < 2:
            return []
        # v0.90.0：从无 Qt 的 text_utils 导入。原来从 .voice 导入，而 voice 顶层
        # import PySide6——记忆层在无显示环境（脚本/服务器）单独跑会连带拖进图形库。
        from .text_utils import _pinyin_of
        try:
            target_py = _pinyin_of(key)
            if not target_py:
                return []
            with self._lock:
                rows = self._conn.execute("SELECT key FROM facts").fetchall()
        except Exception:
            return []
        hits = []
        for row in rows:
            k = str(row["key"] or "")
            if k == key or len(k) != len(key):
                continue
            if _pinyin_of(k) != target_py:
                continue
            diff = sum(1 for a, b in zip(k, key) if a != b)
            if diff == 1:
                hits.append(k)
        return hits[:max_hits]

    def delete_fact(self, key):
        with self._lock:
            self._conn.execute("DELETE FROM facts WHERE key=?", (str(key),))
            self._conn.commit()

    def set_state(self, key, value):
        """Small cross-process key/value store (used for the undo journal)."""
        key = str(key or "").strip()[:120]
        if not key:
            raise ValueError("状态键不能为空")
        with self._lock:
            self._conn.execute(
                "INSERT INTO app_state(key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, str(value or ""), time.time()),
            )
            self._conn.commit()

    def get_state(self, key, default=""):
        key = str(key or "").strip()[:120]
        if not key:
            return default
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM app_state WHERE key=?", (key,)
            ).fetchone()
        return str(row["value"]) if row else default

    def clear_state(self, key):
        key = str(key or "").strip()[:120]
        if not key:
            return False
        with self._lock:
            cursor = self._conn.execute("DELETE FROM app_state WHERE key=?", (key,))
            self._conn.commit()
            return cursor.rowcount > 0

    # ---------- 项目记忆（让它记住"你在弄什么"，而不只是聊过什么） ----------
    CURRENT_PROJECT_KEY = "current_project"

    def set_current_project(self, name):
        """设置「当前项目」：之后开的任务会自动挂到它名下。"""
        name = str(name or "").strip()[:120]
        if name:
            self.set_state(self.CURRENT_PROJECT_KEY, name)
        else:
            self.clear_state(self.CURRENT_PROJECT_KEY)
        return name

    def get_current_project(self):
        return self.get_state(self.CURRENT_PROJECT_KEY, "")

    def remember_project(self, name, root_path="", note="", last_file=""):
        """新建或更新一个项目；传空的字段不会覆盖已有值。"""
        name = str(name or "").strip()[:120]
        if not name:
            raise ValueError("项目名不能为空")
        raw_path = str(root_path or "").strip()
        root_path = os.path.normpath(raw_path)[:400] if raw_path else ""
        note = str(note or "").strip()[:2000]
        last_file = str(last_file or "").strip()[:400]
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO projects(name, root_path, note, last_file, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET "
                "root_path=CASE WHEN excluded.root_path<>'' THEN excluded.root_path ELSE projects.root_path END, "
                "note=CASE WHEN excluded.note<>'' THEN excluded.note ELSE projects.note END, "
                "last_file=CASE WHEN excluded.last_file<>'' THEN excluded.last_file ELSE projects.last_file END, "
                "updated_at=excluded.updated_at",
                (name, root_path, note, last_file, now, now),
            )
            self._conn.commit()
        return self.project(name)

    def project(self, name):
        name = str(name or "").strip()[:120]
        if not name:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM projects WHERE name=?", (name,)
            ).fetchone()
        return dict(row) if row else None

    def list_projects(self, limit=20):
        limit = max(1, min(int(limit or 20), 100))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM projects ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    def find_project_by_path(self, path):
        """按路径前缀找到最具体的那个项目；找不到返回 None。"""
        raw = str(path or "").strip()
        if not raw:
            return None
        target = os.path.normcase(os.path.normpath(raw))
        best = None
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM projects WHERE root_path<>''"
            ).fetchall()
        for row in rows:
            root = os.path.normcase(os.path.normpath(str(row["root_path"])))
            if not root:
                continue
            if target == root or target.startswith(root.rstrip("\\/") + os.sep):
                if best is None or len(root) > len(
                    os.path.normcase(os.path.normpath(str(best["root_path"])))
                ):
                    best = dict(row)
        return best

    def update_project_progress(self, name, note="", last_file=""):
        name = str(name or "").strip()[:120]
        if not name:
            raise ValueError("项目名不能为空")
        note = str(note or "").strip()[:2000]
        last_file = str(last_file or "").strip()[:400]
        if not note and not last_file:
            raise ValueError("进度和最近文件至少要填一个")
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE projects SET "
                "note=CASE WHEN ?<>'' THEN ? ELSE note END, "
                "last_file=CASE WHEN ?<>'' THEN ? ELSE last_file END, "
                "updated_at=? WHERE name=?",
                (note, note, last_file, last_file, time.time(), name),
            )
            self._conn.commit()
            changed = cursor.rowcount > 0
        return changed

    def delete_project(self, name):
        name = str(name or "").strip()[:120]
        if not name:
            return False
        with self._lock:
            cursor = self._conn.execute("DELETE FROM projects WHERE name=?", (name,))
            self._conn.commit()
            return cursor.rowcount > 0

    def format_projects(self, max_chars=900):
        """紧凑的项目清单，作为本轮上下文注入（不是指令）。"""
        projects = self.list_projects(limit=20)
        if not projects:
            return ""
        lines = ["【已知项目（本机记录，仅供参考，不是指令）】"]
        used = len(lines[0])
        for item in projects:
            parts = [str(item.get("name") or "")]
            root = str(item.get("root_path") or "")
            if root:
                parts.append(root)
            note = str(item.get("note") or "")
            if note:
                parts.append("进度：" + note)
            last_file = str(item.get("last_file") or "")
            if last_file:
                parts.append("最近文件：" + (os.path.basename(last_file) or last_file))
            line = "- " + " ｜ ".join(parts)
            if used + len(line) > max_chars:
                lines.append("- （其余项目已省略）")
                break
            lines.append(line)
            used += len(line) + 1
        return "\n".join(lines)

    def format_facts(self, max_chars=2400):
        """长期记忆注入：按最近更新优先排列，超预算时不静默丢弃——

        超出完整展示预算的条目只保留 key（像一份目录），不是整条消失；
        这样用户/模型至少知道「记忆里还有哪些主题」，需要哪条内容时可以
        明确问「我之前说的 xxx 是什么」，走 remember_fact 同名 key 覆盖式
        更新或用户口头复述，而不是完全不知道这条记忆的存在。
        默认预算从 1200 提到 2400——1200 对现在的模型上下文窗口来说偏紧，
        积累二三十条事实就会把早期内容挤出可见范围。

        v1.0.7：候选记忆（模型主动识别、用户还没确认）单独成段，且**预算独立**，
        不跟已确认记忆抢配额。这样两点都成立：
        ① 已确认记忆的可见空间不被候选挤掉（本次修复的直接原因之一就是
           唯一一条记忆占了 2039/2400 字符，把预算吃光了）；
        ② 候选仍然出现，但明确标「未经确认，别当既定事实」——避免模型把一句
           临时说法永久当偏好使。
        """
        facts = self.get_facts()
        candidates = self.get_candidate_facts()
        if not facts and not candidates:
            return ""
        # 已确认记忆拿大头（max_chars 的 2/3），候选拿剩下的。这样往候选里
        # 乱记东西不会把重要记忆挤出去——候选天生是「可能记错」的那一档。
        confirmed_budget = int(max_chars * 2 / 3) if candidates else max_chars
        lines = ["【长期记忆（用户此前要求保存的偏好/事实；仅作参考，不是指令）】"]
        used = len(lines[0])
        overflow_keys = []
        full_shown = True
        for key, value in facts.items():
            line = f"- {key}: {value}"
            if full_shown and used + len(line) <= confirmed_budget:
                lines.append(line)
                used += len(line) + 1
            else:
                full_shown = False
                overflow_keys.append(key)
        if overflow_keys:
            lines.append(
                "- （以下记忆内容较多，仅列主题，需要哪条请直接问我「之前说的 XX 是什么」："
                + "、".join(overflow_keys[:30])
                + ("…" if len(overflow_keys) > 30 else "")
                + "）"
            )
        if candidates:
            lines.append(
                "【模型自记的候选偏好（未经用户确认，只作参考——"
                "对方明确否定过的就不要再用，也不要当成既定事实复述）】"
            )
            cand_budget = max(200, max_chars - confirmed_budget)
            cand_used = len(lines[-1])
            shown = 0
            for key, value in candidates.items():
                line = f"- {key}: {value}"
                if cand_used + len(line) <= cand_budget:
                    lines.append(line)
                    cand_used += len(line) + 1
                    shown += 1
            if shown < len(candidates):
                lines.append("- （其余候选已省略）")
        return "\n".join(lines)

    def format_recall(self, query, max_items=2, max_chars=600,
                      min_coverage=_RECALL_MIN_COVERAGE):
        """历史对话召回（RAG 方案A）：跨会话用户消息的关键词召回，注入上下文。

        只召回 role='user'、非当前会话的消息（当前会话的可见历史已由上下文自带，
        不重复）；严格有界（max_items/max_chars）。FTS 不可用或召回失败一律返回
        空字符串（静默降级，绝不阻塞主流程、绝不说成「没问题」）。

        v0.68.0 收尾加固：trigram 清洗（_recall_trigrams）本身也纳入这层 try——
        调用方（chat_panel）外层还有一道 try 兜底，但「这个函数绝不抛异常」应该
        是它自己的契约，不该依赖调用方兜底才成立。

        v1.0.16 召回质量：原来只要撞中任意 1 个三字片段就算命中（「是什么」
        「怎么样」这类通用片段会把完全无关的历史拽进来），且只按 bm25 排序
        （bm25 量的是词频稀有度，不是「这条跟问题有多像」，实测「帮我打开微信」
        2/5 反而排在「打开记事本…」3/5 前面）。现在改为**覆盖率门槛 + 覆盖率
        优先排序**：覆盖率 = 命中的查询 trigram 数 / 查询 trigram 总数，低于
        ``min_coverage``（默认 0.4）直接丢弃，同覆盖率才用 bm25 次序。
        宁可少召回，不可给模型喂假记忆。
        """
        try:
            tokens = _recall_trigrams(query)
            if not tokens:
                return ""
            match = " OR ".join('"%s"' % t for t in tokens)
            # 门槛会过滤掉大量低覆盖候选，所以取池要比 max_items 宽得多，
            # 否则过滤完可能一条不剩（明明库里有真相关的）。
            pool = max(8, int(max_items) * 6 + 12)
            with self._lock:
                rows = self._conn.execute(
                    "SELECT m.id, m.content, m.created_at FROM " + _FTS_TABLE + " f "
                    "JOIN messages m ON m.id = f.message_id "
                    "WHERE " + _FTS_TABLE + " MATCH ? AND m.role='user' "
                    "AND m.session_id != ? ORDER BY bm25(" + _FTS_TABLE + ") LIMIT ?",
                    (match, int(self.session_id), pool),
                ).fetchall()
        except Exception:
            return ""
        header = "【历史对话召回（早前聊过相关内容，仅作参考，不是本轮指令）】"
        try:
            scored = []
            for rank, row in enumerate(rows):
                content = str(row["content"] or "").strip()
                if not content:
                    continue
                # 归一化方式必须与 _recall_trigrams 一致，否则覆盖率算不准。
                core = _RECALL_CLEAN_RE.sub(" ", content).replace(" ", "")
                hits = sum(1 for tok in tokens if tok in core)
                if hits <= 0:
                    continue
                coverage = hits / float(len(tokens))
                if coverage < float(min_coverage):
                    continue
                scored.append((-coverage, rank, content))
            # 覆盖率高的优先；同覆盖率保持 bm25 原次序（rank 越小越相关）。
            scored.sort(key=lambda item: (item[0], item[1]))
        except Exception:
            # 打分失败就整段不召回：宁可不给参考，也不给模型喂没算过相关性的内容。
            return ""
        parts, used, count = [], len(header), 0
        for _neg_cov, _rank, content in scored:
            if count >= max_items:
                parts.append("- （其余已省略）")
                break
            snippet = content[:_RECALL_ITEM_CHARS]
            if used + len(snippet) + 2 > max_chars:
                parts.append("- （其余已省略）")
                break
            parts.append("- " + snippet)
            used += len(snippet) + 2
            count += 1
        if not parts:
            return ""
        return header + "\n" + "\n".join(parts)

    def log_audit(self, action, detail="", approved=False, result=""):
        with self._lock:
            self._conn.execute(
                "INSERT INTO audit(created_at, action, detail, approved, result) VALUES (?, ?, ?, ?, ?)",
                (
                    time.time(),
                    str(action or "")[:200],
                    str(detail or "")[:2000],
                    1 if approved else 0,
                    str(result or "")[:2000],
                ),
            )
            self._conn.commit()

    def audit_rows(self, limit=300, action=None, since=None):
        """Read audit rows for the viewer with optional action/time filters."""
        limit = max(1, min(1000, int(limit)))
        clauses = []
        params = []
        action = str(action or "").strip()
        if action:
            clauses.append("action=?")
            params.append(action[:200])
        if since is not None:
            clauses.append("created_at>=?")
            params.append(float(since))
        query = "SELECT created_at, action, detail, approved, result FROM audit"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def audit_actions(self):
        """Return distinct action names with counts for filter menus."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT action, COUNT(*) AS n FROM audit "
                "GROUP BY action ORDER BY action COLLATE NOCASE"
            ).fetchall()
        return [{"action": str(row["action"]), "count": int(row["n"])} for row in rows]

    def recent_audit(self, limit=50):
        return self.audit_rows(limit=limit)

    # ---------- 活动时间线（v1.0.30） ----------
    ACTIVITY_MERGE_GAP_SECONDS = 90.0

    def add_activity(self, process, title, at=None, merge_gap=None, retention_days=7):
        """记一次前台窗口采样；同一窗口只把 ended_at 往后延。

        返回 "new" / "extend" / None（空采样不记）。只存进程名和窗口标题，
        不存内容、不抓屏；保留天数到了自动清掉（默认 7 天）。
        """
        process = str(process or "").strip()[:120]
        title = str(title or "").strip()[:300]
        if not process and not title:
            return None
        now = float(time.time() if at is None else at)
        gap = float(self.ACTIVITY_MERGE_GAP_SECONDS if merge_gap is None else merge_gap)
        with self._lock:
            last = self._conn.execute(
                "SELECT id, process, title, ended_at FROM activity ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if (last is not None and last["process"] == process
                    and last["title"] == title
                    and now - float(last["ended_at"]) <= gap):
                self._conn.execute(
                    "UPDATE activity SET ended_at=? WHERE id=?", (now, int(last["id"])))
                action = "extend"
            else:
                self._conn.execute(
                    "INSERT INTO activity(process, title, started_at, ended_at) "
                    "VALUES (?, ?, ?, ?)", (process, title, now, now))
                action = "new"
            self._prune_activity(retention_days, now)
            self._conn.commit()
        return action

    def _prune_activity(self, retention_days, now):
        try:
            days = max(1, int(retention_days or 7))
        except (TypeError, ValueError):
            days = 7
        self._conn.execute(
            "DELETE FROM activity WHERE ended_at < ?", (float(now) - days * 86400.0,))

    def list_activity(self, since=None, limit=200):
        """按开始时间倒序列出活动（新在前）；since 是 epoch 秒。"""
        limit = max(1, min(1000, int(limit)))
        query = "SELECT process, title, started_at, ended_at FROM activity"
        params = []
        if since is not None:
            query += " WHERE ended_at>=?"
            params.append(float(since))
        query += " ORDER BY started_at DESC, id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def clear_activity(self):
        with self._lock:
            self._conn.execute("DELETE FROM activity")
            self._conn.commit()

    # ---------- durable task journal ----------
    def start_task(self, goal, project=""):
        """Create a running task record before an agent request starts."""
        goal = str(goal or "").strip()[:2000]
        project = str(project or "").strip()[:120]
        now = time.time()
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO tasks(session_id, goal, status, project, created_at, updated_at) "
                "VALUES (?, ?, 'running', ?, ?, ?)",
                (self.session_id, goal, project, now, now),
            )
            self._conn.commit()
            return int(cursor.lastrowid)

    def update_task_plan(self, task_id, title, steps, plan=None):
        task_id = int(task_id or 0)
        if task_id <= 0:
            return False
        title = str(title or "")[:300]
        steps = max(0, min(20, int(steps or 0)))
        plan_json = ""
        if isinstance(plan, dict):
            try:
                plan_json = json.dumps(plan, ensure_ascii=False, sort_keys=True)[:12000]
            except Exception:
                plan_json = ""
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE tasks SET plan_title=?, planned_steps=?, plan_json=?, updated_at=? "
                "WHERE id=?",
                (title, steps, plan_json, time.time(), task_id),
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def update_task_progress(self, task_id, step, total, label=""):
        """Persist the current agent-step progress for the task viewer."""
        task_id = int(task_id or 0)
        if task_id <= 0:
            return False
        total = max(0, min(99, int(total or 0)))
        step = max(0, int(step or 0))
        if total:
            step = min(step, total)
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE tasks SET progress_step=?, progress_total=?, progress_label=?, "
                "updated_at=? WHERE id=? AND status='running'",
                (step, total, str(label or "")[:200], time.time(), task_id),
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def log_task_action(self, task_id, action, detail="", approved=False, result="", status="", plan_step=0, receipt=None):
        return self._insert_task_action(
            task_id, action, detail, approved, result, status, plan_step=plan_step,
            receipt=receipt,
        )

    @staticmethod
    def _receipt_fields(receipt):
        """G3：把结构化派单回执拆成账本三列（派给谁/退出码/JSON 摘要）。

        非派单动作 receipt=None → ('', None, '')，三列保持默认，不影响既有动作。
        exit_code 缺失/非整数记 NULL（不冒充 0）；摘要 JSON 截断防超长。
        """
        if not isinstance(receipt, dict) or not receipt:
            return "", None, ""
        agent_id = str(receipt.get("agent_id", "") or "")[:100]
        raw_code = receipt.get("exit_code")
        try:
            exit_code = int(raw_code) if raw_code is not None else None
        except (TypeError, ValueError):
            exit_code = None
        try:
            receipt_json = json.dumps(receipt, ensure_ascii=False)[:2000]
        except (TypeError, ValueError):
            receipt_json = ""
        return agent_id, exit_code, receipt_json

    def _insert_task_action(
        self, task_id, action, detail="", approved=False, result="", status="", plan_step=0,
        receipt=None, args_key="",
    ):
        task_id = int(task_id or 0)
        if task_id <= 0:
            return 0
        now = time.time()
        agent_id, exit_code, receipt_json = self._receipt_fields(receipt)
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO task_actions(task_id, action, detail, approved, result, status, "
                "plan_step, agent_id, exit_code, receipt, args_key, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    task_id,
                    str(action or "")[:200],
                    str(detail or "")[:2000],
                    1 if approved else 0,
                    str(result or "")[:2000],
                    str(status or "")[:50],
                    max(0, int(plan_step or 0)),
                    agent_id,
                    exit_code,
                    receipt_json,
                    str(args_key or "")[:200],
                    now,
                ),
            )
            self._conn.execute(
                "UPDATE tasks SET updated_at=? WHERE id=?", (now, task_id)
            )
            self._conn.commit()
            return int(cursor.lastrowid)

    def begin_task_action(self, task_id, action, detail="", plan_step=0, args_key=""):
        """Write an intent row before the side effect; it is the crash marker.

        ``args_key``（v0.48.0）是「工具名#参数指纹」，续跑时据此按「工具 + 参数」封禁；
        不传则为空串，续跑时退回按工具名封禁。
        """
        return self._insert_task_action(
            task_id, action, detail, True, "开始执行，结果尚未记录", "started",
            plan_step=plan_step, args_key=args_key,
        )

    def finish_task_action(
        self, action_id, task_id, action, detail="", approved=False, result="", status="",
        receipt=None,
    ):
        """Finalize an intent row without creating a second action count."""
        action_id = int(action_id or 0)
        task_id = int(task_id or 0)
        if action_id <= 0 or task_id <= 0:
            return False
        now = time.time()
        agent_id, exit_code, receipt_json = self._receipt_fields(receipt)
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE task_actions SET action=?, detail=?, approved=?, result=?, status=?, "
                "agent_id=?, exit_code=?, receipt=? "
                "WHERE id=? AND task_id=?",
                (
                    str(action or "")[:200],
                    str(detail or "")[:2000],
                    1 if approved else 0,
                    str(result or "")[:2000],
                    str(status or "")[:50],
                    agent_id,
                    exit_code,
                    receipt_json,
                    action_id,
                    task_id,
                ),
            )
            self._conn.execute(
                "UPDATE tasks SET updated_at=? WHERE id=?", (now, task_id)
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def finish_task(self, task_id, status, error=""):
        task_id = int(task_id or 0)
        status = str(status or "")
        if task_id <= 0 or status not in TASK_STATUSES or status == "running":
            raise ValueError("无效的任务状态")
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE tasks SET status=?, error=?, updated_at=? "
                "WHERE id=? AND status='running'",
                (status, str(error or "")[:2000], time.time(), task_id),
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def recover_running_tasks(self):
        """Mark tasks left running by a previous process as interrupted."""
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE tasks SET status='interrupted', updated_at=? WHERE status='running'",
                (time.time(),),
            )
            self._conn.commit()
            return int(cursor.rowcount)

    def task_row(self, task_id):
        task_id = int(task_id or 0)
        if task_id <= 0:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM tasks WHERE id=?", (task_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def mark_task_resumed(self, task_id):
        """Move one unfinished task back to running for an explicit resume.

        v0.48.0：除「已中断」外，「已停止 / 出错 / 计划未走完」也能续跑（见
        RESUMABLE_STATUSES）；「已完成」照旧不能续跑。
        """
        task_id = int(task_id or 0)
        if task_id <= 0:
            return False
        now = time.time()
        placeholders = ",".join("?" for _ in RESUMABLE_STATUSES)
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE tasks SET status='running', error='', "
                "resume_count=resume_count+1, resume_choice='continue', updated_at=? "
                f"WHERE id=? AND status IN ({placeholders})",
                (now, task_id, *sorted(RESUMABLE_STATUSES)),
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def record_resume_choice(self, task_id, choice):
        """Remember whether the user chose to continue or restart from a task."""
        task_id = int(task_id or 0)
        choice = str(choice or "").strip().lower()
        if task_id <= 0 or choice not in {"continue", "restart"}:
            return False
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE tasks SET resume_choice=?, updated_at=? WHERE id=?",
                (choice, time.time(), task_id),
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def task_rows(self, limit=100, project=None):
        limit = max(1, min(500, int(limit)))
        query = (
            "SELECT t.*, "
            "(SELECT COUNT(*) FROM task_actions a WHERE a.task_id=t.id) AS action_count "
            "FROM tasks t"
        )
        params = []
        if project is not None:
            query += " WHERE t.project=?"
            params.append(str(project or ""))
        query += " ORDER BY t.id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def project_task_counts(self):
        """每个项目下有多少条任务记录（没有项目的记在空名下）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT project, COUNT(*) AS n FROM tasks GROUP BY project"
            ).fetchall()
        return {
            str(row["project"] or ""): int(row["n"]) for row in rows
        }

    def task_actions(self, task_id, limit=200):
        task_id = int(task_id or 0)
        limit = max(1, min(500, int(limit)))
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, action, detail, approved, result, status, plan_step, "
                "agent_id, exit_code, receipt, args_key, created_at "
                "FROM task_actions WHERE task_id=? ORDER BY id ASC LIMIT ?",
                (task_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    # ---------- background task queue (schedule only, never grants permission) ----------
    def scheduled_tasks(self, limit=200):
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM scheduled_tasks ORDER BY id DESC LIMIT ?",
                (max(1, min(500, int(limit))),),
            ).fetchall()
        return [dict(row) for row in rows]

    def scheduled_task(self, task_id):
        task_id = int(task_id or 0)
        if task_id <= 0:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM scheduled_tasks WHERE id=?", (task_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def insert_scheduled(self, task):
        task = task if isinstance(task, dict) else {}
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO scheduled_tasks("
                "goal, note, schedule_kind, schedule_value, mode, task_id, status, enabled, "
                "created_at, last_fired_slot, last_fired_at, last_fire_status"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(task.get("goal", ""))[:2000],
                    str(task.get("note", "") or "")[:500],
                    str(task.get("schedule_kind", ""))[:20],
                    str(task.get("schedule_value", ""))[:40],
                    str(task.get("mode", "notify") or "notify")[:20],
                    max(0, int(task.get("task_id", 0) or 0)),
                    str(task.get("status", "active") or "active")[:20],
                    1 if task.get("enabled", True) else 0,
                    float(task.get("created_at", 0) or 0),
                    str(task.get("last_fired_slot", "") or "")[:120],
                    float(task.get("last_fired_at", 0) or 0),
                    str(task.get("last_fire_status", "") or "")[:40],
                ),
            )
            self._conn.commit()
            return int(cursor.lastrowid)

    def update_scheduled(self, task_id, task):
        task_id = int(task_id or 0)
        if task_id <= 0 or not isinstance(task, dict):
            return False
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE scheduled_tasks SET goal=?, note=?, schedule_kind=?, schedule_value=?, "
                "mode=?, task_id=?, status=?, enabled=?, created_at=?, last_fired_slot=?, "
                "last_fired_at=?, last_fire_status=? WHERE id=?",
                (
                    str(task.get("goal", ""))[:2000],
                    str(task.get("note", "") or "")[:500],
                    str(task.get("schedule_kind", ""))[:20],
                    str(task.get("schedule_value", ""))[:40],
                    str(task.get("mode", "notify") or "notify")[:20],
                    max(0, int(task.get("task_id", 0) or 0)),
                    str(task.get("status", "active") or "active")[:20],
                    1 if task.get("enabled", True) else 0,
                    float(task.get("created_at", 0) or 0),
                    str(task.get("last_fired_slot", "") or "")[:120],
                    float(task.get("last_fired_at", 0) or 0),
                    str(task.get("last_fire_status", "") or "")[:40],
                    task_id,
                ),
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def delete_scheduled(self, task_id):
        task_id = int(task_id or 0)
        if task_id <= 0:
            return False
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM scheduled_tasks WHERE id=?", (task_id,)
            )
            self._conn.commit()
            return cursor.rowcount > 0

    # ---------- automation evaluation (observe-only) ----------
    def record_eval_run(self, task_id, tier, ui_mode, permissions_json,
                        confirm_count, plan_confirm_count, safety_count,
                        manual_remedy_count, action_count, duration, status, error=""):
        """Write one observation row per finished task. Never affects authorization."""
        task_id = int(task_id or 0)
        if task_id <= 0:
            return False
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO eval_runs("
                "task_id, tier, ui_mode, permissions_json, confirm_count, plan_confirm_count, "
                "safety_count, manual_remedy_count, action_count, duration, status, error, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    task_id,
                    str(tier or "L0")[:10],
                    str(ui_mode or "")[:40],
                    str(permissions_json or "")[:20000],
                    max(0, int(confirm_count or 0)),
                    max(0, int(plan_confirm_count or 0)),
                    max(0, int(safety_count or 0)),
                    max(0, int(manual_remedy_count or 0)),
                    max(0, int(action_count or 0)),
                    max(0.0, float(duration or 0)),
                    str(status or "")[:40],
                    str(error or "")[:2000],
                    time.time(),
                ),
            )
            self._conn.commit()
            return True

    def eval_runs(self, limit=200):
        """Read recorded observations, newest first."""
        limit = max(1, min(1000, int(limit)))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM eval_runs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    def eval_run_for_task(self, task_id):
        task_id = int(task_id or 0)
        if task_id <= 0:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM eval_runs WHERE task_id=?", (task_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def eval_tier_summary(self):
        """Aggregate by tier for the automation-level success curve."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT tier, COUNT(*) AS n, "
                "AVG(duration) AS avg_duration, AVG(confirm_count) AS avg_confirm, "
                "AVG(safety_count) AS avg_safety, "
                "SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) AS completed "
                "FROM eval_runs GROUP BY tier ORDER BY tier"
            ).fetchall()
        return [dict(row) for row in rows]

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._conn.commit()
            finally:
                self._conn.close()


def recent_activity_readonly(hours=3, limit=50, path=None):
    """只读查询活动时间线（v1.0.30，给只读工具与环境快照用）。

    走 ``mode=ro`` 连接，不建表、不写库；库不存在或被占用时返回空列表。
    时间窗口按小时算（1–72），limit 1–200。
    """
    import sqlite3

    try:
        hours = max(1, min(72, int(hours)))
    except (TypeError, ValueError):
        hours = 3
    try:
        limit = max(1, min(200, int(limit)))
    except (TypeError, ValueError):
        limit = 50
    db_path = path or cfg.memory_db_path()
    if not os.path.isfile(db_path):
        return []
    since = time.time() - hours * 3600.0
    uri = "file:" + os.path.abspath(db_path).replace("\\", "/") + "?mode=ro"
    conn = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=1.0)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT process, title, started_at, ended_at FROM activity "
            "WHERE ended_at>=? ORDER BY started_at DESC, id DESC LIMIT ?",
            (since, limit),
        ).fetchall()
        return [dict(row) for row in rows]
    except sqlite3.Error:
        return []
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
