"""Read-only metadata index plus an opt-in document content index.

The metadata index stores only path/name/extension/size/mtime and never reads
file contents.  :meth:`FileIndex.index_content` additionally extracts text
from supported documents (reusing ``document_reader``'s validated extractors),
slices it into chunks and stores them in a separate FTS5 table so
:meth:`FileIndex.search_content` can locate a file by *what is inside it*.
Content indexing only ever runs over files already present in the metadata
index (i.e. inside the user's Desktop/Documents/Downloads); it never follows
reparse points, never opens a GUI app, never executes anything, and skips
images/encrypted/oversized files.  Nothing is uploaded by this module.

SQLite FTS5 is used for substring search when available (trigram tokenizer);
older SQLite builds transparently fall back to LIKE.
"""
import os
import sqlite3
import threading
import time
import urllib.request

from . import config as cfg

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    path TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    ext TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    mtime REAL NOT NULL DEFAULT 0,
    root TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_files_name ON files(name);
CREATE INDEX IF NOT EXISTS idx_files_ext ON files(ext);
CREATE INDEX IF NOT EXISTS idx_files_mtime ON files(mtime);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
"""

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(
    name, path, tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS files_fts_ai AFTER INSERT ON files BEGIN
    INSERT INTO files_fts(rowid, name, path) VALUES (new.rowid, new.name, new.path);
END;
CREATE TRIGGER IF NOT EXISTS files_fts_ad AFTER DELETE ON files BEGIN
    DELETE FROM files_fts WHERE rowid = old.rowid;
END;
CREATE TRIGGER IF NOT EXISTS files_fts_au AFTER UPDATE ON files BEGIN
    DELETE FROM files_fts WHERE rowid = old.rowid;
    INSERT INTO files_fts(rowid, name, path) VALUES (new.rowid, new.name, new.path);
END;
"""

# Content index: one row per (path, chunk).  doc_chunks stores the readable
# snippet text; doc_fts is the trigram FTS mirror.  The same trigger pattern
# as files_fts keeps the mirror in sync; deletions cascade via triggers.
CONTENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS doc_chunks (
    path TEXT NOT NULL,
    chunk_index INTEGER NOT NULL,
    text TEXT NOT NULL,
    PRIMARY KEY (path, chunk_index)
);
CREATE INDEX IF NOT EXISTS idx_doc_chunks_path ON doc_chunks(path);
CREATE TABLE IF NOT EXISTS doc_state (
    path TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL DEFAULT '',
    chunks INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT ''
);
"""

CONTENT_FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS doc_fts USING fts5(
    text, path UNINDEXED, tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS doc_fts_ai AFTER INSERT ON doc_chunks BEGIN
    INSERT INTO doc_fts(rowid, text, path) VALUES (new.rowid, new.text, new.path);
END;
CREATE TRIGGER IF NOT EXISTS doc_fts_ad AFTER DELETE ON doc_chunks BEGIN
    DELETE FROM doc_fts WHERE rowid = old.rowid;
END;
CREATE TRIGGER IF NOT EXISTS doc_fts_au AFTER UPDATE ON doc_chunks BEGIN
    DELETE FROM doc_fts WHERE rowid = old.rowid;
    INSERT INTO doc_fts(rowid, text, path) VALUES (new.rowid, new.text, new.path);
END;
"""

# Content extraction bounds: bounded bulk indexing, never a whole disk.
CONTENT_MAX_FILE_BYTES = 20 * 1024 * 1024   # skip files larger than 20MB
CONTENT_CHUNK_CHARS = 800                   # overlapping slices
CONTENT_CHUNK_OVERLAP = 100
CONTENT_MAX_CHARS_PER_FILE = 200000         # cap extracted text per document
# v1.0.30：正文索引每次默认处理 1500 个文件（原 400）。桌面/文档/下载的常见文档量
# 在千级，400 会造成「搜得到文件名、搜不到正文」的错觉；上限仍是 5000。
CONTENT_DEFAULT_MAX_FILES = 1500            # per indexing run
CONTENT_MAX_FILES_CAP = 5000

# v1.0.26：resolve_name 在「最近改过的文件」里按读音找候选时取的行数（上限防大索引）。
RECENT_ENTRIES_LIMIT = 1500
RECENT_ENTRIES_CAP = 5000

_refresh_lock = threading.Lock()
_refresh_started = False


def refresh_in_background(max_files=CONTENT_DEFAULT_MAX_FILES):
    """启动后空闲时在后台增量刷新一次正文索引（v1.0.30）。

    只启动一次；失败静默（索引是锦上添花，不能影响主程序）。返回是否真的启动了。
    调用方负责挑时机（启动 5 分钟后、接着电源时）。
    """
    global _refresh_started
    with _refresh_lock:
        if _refresh_started:
            return False
        _refresh_started = True

    def run():
        index = None
        try:
            index = FileIndex()
            index.ensure_indexed()
            index.index_content(max_files=max_files)
        except Exception:
            pass
        finally:
            if index is not None:
                try:
                    index.close()
                except Exception:
                    pass

    threading.Thread(target=run, name="file-index-refresh", daemon=True).start()
    return True


def _content_fingerprint(size, mtime):
    """mtime/size fingerprint for incremental re-indexing."""
    return "%d:%d" % (int(size), int(mtime * 1_000_000))


def _slice_text(text, size=CONTENT_CHUNK_CHARS, overlap=CONTENT_CHUNK_OVERLAP):
    """Split text into overlapping chunks; whitespace/empties dropped."""
    text = str(text or "")
    if not text.strip():
        return []
    size = max(200, min(4000, int(size)))
    overlap = max(0, min(size // 2, int(overlap)))
    step = size - overlap
    chunks = []
    start = 0
    total = len(text)
    while start < total:
        chunk = text[start:start + size].strip()
        if chunk:
            chunks.append(chunk)
        if start + size >= total:
            break
        start += step
    return chunks

# Never walk into these even when a user folder contains them.
SKIP_DIRS = {
    "AppData",
    "$Recycle.Bin",
    "System Volume Information",
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "env",
    ".cache",
    ".gradle",
    ".idea",
}
SKIP_DIR_PREFIXES = (".",)
MAX_DEPTH = 12


def default_roots():
    """Return the user's Desktop/Documents/Downloads, using Windows registry."""
    roots = []
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
        ) as key:
            for name in ("Desktop", "Personal", "{374DE290-123F-4565-9164-39C4925E467B}"):
                try:
                    value, _kind = winreg.QueryValueEx(key, name)
                except OSError:
                    continue
                path = os.path.expandvars(str(value))
                if path and os.path.isdir(path):
                    roots.append(path)
    except Exception:
        pass

    home = os.path.expanduser("~")
    for name in ("Desktop", "Documents", "Downloads"):
        path = os.path.join(home, name)
        if os.path.isdir(path):
            roots.append(path)

    result = []
    seen = set()
    for path in roots:
        try:
            path = os.path.realpath(path)
        except OSError:
            continue
        key = os.path.normcase(path)
        if key not in seen and os.path.isdir(path):
            seen.add(key)
            result.append(path)
    return result


def _escape_like(value):
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _fts_phrase(value):
    """Build a safe FTS5 quoted phrase; syntax characters stay data."""
    return '"' + str(value).replace('"', '""') + '"'


def recent_entries_readonly(limit=RECENT_ENTRIES_LIMIT, path=None):
    """最近修改过的文件行（name/path/ext/size/mtime），按修改时间倒序（v1.0.26）。

    供「按读音找名字」在最近文件里找候选。特意不构造 :class:`FileIndex`：它每次
    初始化都要跑一遍建表语句和两个全文索引的反连接检查，索引库不在系统缓存里
    时要等好几秒；这里只读连接、只走 mtime 索引，毫秒级。

    只读——不建表、不触发扫描、不检查文件是否还在、不读内容。索引库不存在、
    还没建过表或被占用时返回空列表，不让调用方去处理这些。
    """
    limit = max(1, min(RECENT_ENTRIES_CAP, int(limit or RECENT_ENTRIES_LIMIT)))
    target = path or cfg.file_index_db_path()
    if not target or not os.path.isfile(target):
        return []
    uri = "file:%s?mode=ro" % urllib.request.pathname2url(os.path.abspath(target))
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=1.0)
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT name, path, ext, size, mtime FROM files ORDER BY mtime DESC LIMIT ?",
                (limit,),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    return [dict(row) for row in rows]


class FileIndex:
    """SQLite-backed metadata index; one instance per caller/thread."""

    def __init__(self, path=None):
        self.path = path or cfg.file_index_db_path()
        folder = os.path.dirname(self.path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._fts_enabled = False
        self._content_fts_enabled = False
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.executescript(CONTENT_SCHEMA)
            try:
                self._conn.executescript(FTS_SCHEMA)
                self._conn.execute(
                    "INSERT INTO files_fts(rowid, name, path) "
                    "SELECT rowid, name, path FROM files "
                    "WHERE rowid NOT IN (SELECT rowid FROM files_fts)"
                )
                self._fts_enabled = True
            except sqlite3.OperationalError:
                # FTS5/trigram is optional.  Do not break search on a build
                # without it; LIKE remains the compatibility path.
                self._fts_enabled = False
            try:
                self._conn.executescript(CONTENT_FTS_SCHEMA)
                self._conn.execute(
                    "INSERT INTO doc_fts(rowid, text, path) "
                    "SELECT rowid, text, path FROM doc_chunks "
                    "WHERE rowid NOT IN (SELECT rowid FROM doc_fts)"
                )
                self._content_fts_enabled = True
            except sqlite3.OperationalError:
                self._content_fts_enabled = False
            self._conn.commit()

    def _meta(self, key, default=""):
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM meta WHERE key=?", (key,)
            ).fetchone()
        return row["value"] if row is not None else default

    def _set_meta(self, key, value):
        with self._lock:
            self._conn.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )
            self._conn.commit()

    def status(self):
        with self._lock:
            count = self._conn.execute("SELECT COUNT(*) AS n FROM files").fetchone()["n"]
            try:
                cfiles = self._conn.execute("SELECT COUNT(*) AS n FROM doc_state").fetchone()["n"]
                cchunks = self._conn.execute("SELECT COUNT(*) AS n FROM doc_chunks").fetchone()["n"]
            except sqlite3.OperationalError:
                cfiles, cchunks = 0, 0
        return {
            "indexed_count": int(count),
            "last_scan": float(self._meta("last_scan", "0") or 0),
            "roots": self._meta("roots", "").split("\n") if self._meta("roots", "") else [],
            "database": self.path,
            "fts5": bool(self._fts_enabled),
            "content_files": int(cfiles),
            "content_chunks": int(cchunks),
            "content_fts": bool(self._content_fts_enabled),
        }

    def ensure_indexed(self, max_age=300, max_files=50000, roots=None):
        """Refresh a stale index; return current metadata.

        A recent index is returned without walking folders.  ``max_age`` is
        deliberately short by default so a later search sees new/deleted
        files; each actual refresh is still incremental at the database level.
        """
        status = self.status()
        age = time.time() - float(status["last_scan"] or 0)
        if not roots and status["indexed_count"] and age < max(60, int(max_age)):
            return status
        self.index_roots(roots=roots, max_files=max_files)
        return self.status()

    def _existing_rows(self, roots):
        if not roots:
            return {}
        marks = ",".join("?" for _ in roots)
        rows = self._conn.execute(
            "SELECT path, size, mtime, root FROM files WHERE root IN (%s)" % marks,
            tuple(roots),
        ).fetchall()
        return {str(row["path"]): row for row in rows}

    def index_roots(self, roots=None, max_files=50000, incremental=True):
        """Scan metadata, updating only changed rows and removing vanished ones.

        The full directory tree is still walked on an explicit refresh because
        adding/removing a file can change any descendant.  Database writes are
        incremental: unchanged files are not upserted and missing files are
        removed only after a complete, error-free scan of the selected roots.
        """
        requested = []
        seen_roots = set()
        for raw in roots or default_roots():
            try:
                root = os.path.realpath(str(raw))
            except OSError:
                continue
            key = os.path.normcase(root)
            if key not in seen_roots and os.path.isdir(root):
                seen_roots.add(key)
                requested.append(root)
        roots = requested
        if not roots:
            return {
                "indexed": 0, "new": 0, "updated": 0, "unchanged": 0,
                "deleted": 0, "truncated": False, "roots": [],
                "errors": ["没有可扫描目录"],
            }

        max_files = max(1, min(200000, int(max_files)))
        rows = []
        errors = []
        truncated = False
        for root in roots:
            root_depth = root.rstrip(os.sep).count(os.sep)
            try:
                for current, dirs, files in os.walk(root, topdown=True, followlinks=False):
                    depth = current.rstrip(os.sep).count(os.sep) - root_depth
                    if depth >= MAX_DEPTH:
                        dirs[:] = []
                        continue
                    dirs[:] = [
                        name for name in dirs
                        if name not in SKIP_DIRS
                        and not name.startswith(SKIP_DIR_PREFIXES)
                        and not os.path.islink(os.path.join(current, name))
                    ]
                    for name in files:
                        if len(rows) >= max_files:
                            truncated = True
                            break
                        path = os.path.join(current, name)
                        try:
                            info = os.stat(path, follow_symlinks=False)
                            if not os.path.isfile(path) or os.path.islink(path):
                                continue
                            if info.st_size < 0:
                                continue
                            ext = os.path.splitext(name)[1].lower()
                            rows.append((
                                path, name[:300], ext[:20], int(info.st_size),
                                float(info.st_mtime), root,
                            ))
                        except OSError:
                            continue
                    if truncated:
                        break
            except OSError as exc:
                errors.append(f"{root}：{exc}")
            if truncated:
                break

        with self._lock:
            existing = self._existing_rows(roots) if incremental else {}
            changed = []
            new_count = 0
            updated_count = 0
            unchanged_count = 0
            seen = set()
            for row in rows:
                path, name, ext, size, mtime, root = row
                seen.add(path)
                old = existing.get(path)
                if old is None:
                    new_count += 1
                    changed.append(row)
                elif (
                    int(old["size"]) != size
                    or float(old["mtime"]) != mtime
                    or str(old["root"]) != root
                ):
                    updated_count += 1
                    changed.append(row)
                else:
                    unchanged_count += 1
            missing = []
            deleted_count = 0
            # A truncated or errored walk is not proof that unseen paths were
            # deleted.  Only a complete scan may remove index rows.
            if not truncated and not errors and incremental:
                missing = [path for path in existing if path not in seen]
                if missing:
                    self._conn.executemany(
                        "DELETE FROM files WHERE path=?", [(path,) for path in missing]
                    )
                    deleted_count = len(missing)
            if changed:
                self._conn.executemany(
                    "INSERT INTO files(path, name, ext, size, mtime, root) "
                    "VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(path) DO UPDATE SET name=excluded.name, ext=excluded.ext, "
                    "size=excluded.size, mtime=excluded.mtime, root=excluded.root",
                    changed,
                )
            if not incremental:
                # A full refresh still prunes paths in these roots that were
                # not observed, but only after a complete walk.
                if not truncated and not errors:
                    stale = self._conn.execute(
                        "SELECT path FROM files WHERE root IN (%s)" % ",".join("?" for _ in roots),
                        tuple(roots),
                    ).fetchall()
                    old_paths = [str(item["path"]) for item in stale if str(item["path"]) not in seen]
                    if old_paths:
                        self._conn.executemany(
                            "DELETE FROM files WHERE path=?", [(path,) for path in old_paths]
                        )
                        deleted_count = len(old_paths)
            self._conn.execute(
                "INSERT INTO meta(key, value) VALUES ('last_scan', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(time.time()),),
            )
            self._conn.execute(
                "INSERT INTO meta(key, value) VALUES ('roots', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                ("\n".join(roots),),
            )
            self._conn.commit()

        return {
            "indexed": len(rows),
            "new": new_count,
            "updated": updated_count,
            "unchanged": unchanged_count,
            "deleted": deleted_count,
            "truncated": truncated,
            "roots": roots,
            "errors": errors,
        }

    def _like_where(self, query, extension, days):
        clauses = []
        params = []
        if query:
            escaped = _escape_like(query)
            clauses.append("(f.name LIKE ? ESCAPE '\\' OR f.path LIKE ? ESCAPE '\\')")
            params.extend([f"%{escaped}%", f"%{escaped}%"])
        if extension:
            clauses.append("f.ext=?")
            params.append(extension)
        if days is not None:
            clauses.append("f.mtime>=?")
            params.append(time.time() - days * 86400)
        return clauses, params

    def _search_rows(self, query, extension, days, limit):
        clauses, params = self._like_where(query, extension, days)
        like_sql = "SELECT f.path, f.name, f.ext, f.size, f.mtime FROM files f"
        if clauses:
            like_sql += " WHERE " + " AND ".join(clauses)
        like_sql += " ORDER BY f.mtime DESC LIMIT ?"
        like_params = list(params) + [limit * 3]
        with self._lock:
            if query and self._fts_enabled and len(query) >= 3:
                fts_clauses = ["files_fts MATCH ?"] + clauses
                fts_sql = (
                    "SELECT f.path, f.name, f.ext, f.size, f.mtime FROM files f "
                    "JOIN files_fts ON files_fts.rowid=f.rowid WHERE "
                    + " AND ".join(fts_clauses)
                    + " ORDER BY f.mtime DESC LIMIT ?"
                )
                fts_params = [_fts_phrase(query)] + list(params) + [limit * 3]
                try:
                    rows = self._conn.execute(fts_sql, fts_params).fetchall()
                    if rows:
                        return rows
                except sqlite3.OperationalError:
                    pass
            return self._conn.execute(like_sql, like_params).fetchall()

    def search(self, query="", extension="", days=None, limit=20):
        query = str(query or "").strip()[:200]
        extension = str(extension or "").strip().lower()
        if extension and not extension.startswith("."):
            extension = "." + extension
        extension = extension[:20]
        limit = max(1, min(50, int(limit or 20)))
        if days is not None:
            try:
                days = max(1, min(3650, int(days)))
            except (TypeError, ValueError):
                days = None

        rows = self._search_rows(query, extension, days, limit)
        results = []
        missing = []
        for row in rows:
            path = str(row["path"])
            if not os.path.isfile(path):
                missing.append(path)
                continue
            stamp = float(row["mtime"] or 0)
            results.append({
                "name": str(row["name"]),
                "path": path,
                "extension": str(row["ext"]),
                "size": int(row["size"] or 0),
                "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp)) if stamp else "",
                "mtime": stamp,
            })
            if len(results) >= limit:
                break

        if missing:
            with self._lock:
                self._conn.executemany(
                    "DELETE FROM files WHERE path=?", [(path,) for path in missing]
                )
                self._conn.commit()
        return results

    def index_content(self, roots=None, max_files=CONTENT_DEFAULT_MAX_FILES,
                      require_user_root=True):
        """Extract text from supported documents already in the metadata index.

        Only files recorded in ``files`` (i.e. seen during a bounded scan of
        the given/user roots) are considered.  Each file is re-extracted only
        when its size/mtime fingerprint changed.  Extraction failures are
        recorded per-file and never abort the run.  Returns a report with
        counters; the caller decides whether to surface it.
        """
        from . import document_reader  # lazy: document_reader imports file_index

        max_files = max(1, min(CONTENT_MAX_FILES_CAP, int(max_files or CONTENT_DEFAULT_MAX_FILES)))
        if roots:
            wanted = []
            for raw in roots:
                try:
                    wanted.append(os.path.normcase(os.path.realpath(str(raw))))
                except OSError:
                    continue
        else:
            wanted = None

        with self._lock:
            rows = self._conn.execute(
                "SELECT path, name, ext, size, mtime, root FROM files ORDER BY mtime DESC"
            ).fetchall()
            states = {
                str(r["path"]): r for r in self._conn.execute(
                    "SELECT path, fingerprint FROM doc_state"
                ).fetchall()
            }
        candidates = []
        # v0.92.0 修复：skipped 计数器之前声明后从未递增，一直返回 0，是死代码——
        # 这里统计被下面任一 continue 过滤掉的文件数（扩展名不支持/不在指定根目录/
        # 超过大小上限/指纹未变化已索引过），与返回报告里 "skipped" 字段的文档含义
        # 对齐。注意：这个计数只覆盖「候选列表构建阶段」的跳过，提取失败走的是
        # 独立的 failed 计数器，不混进这里。
        skipped_count = 0
        for row in rows:
            path = str(row["path"])
            ext = str(row["ext"] or "")
            if ext not in (document_reader.TEXT_EXTENSIONS
                           | document_reader.OFFICE_EXTENSIONS
                           | document_reader.PDF_EXTENSIONS):
                skipped_count += 1
                continue
            if wanted is not None:
                try:
                    root_key = os.path.normcase(os.path.realpath(str(row["root"])))
                except OSError:
                    skipped_count += 1
                    continue
                if root_key not in wanted:
                    skipped_count += 1
                    continue
            if int(row["size"] or 0) > CONTENT_MAX_FILE_BYTES:
                skipped_count += 1
                continue
            fingerprint = _content_fingerprint(row["size"], row["mtime"])
            state = states.get(path)
            if state is not None and str(state["fingerprint"]) == fingerprint:
                skipped_count += 1
                continue
            candidates.append((path, fingerprint, ext))

        indexed = 0
        failed = 0
        chunks_written = 0
        for path, fingerprint, _ext in candidates[:max_files]:
            try:
                text = document_reader.extract_full_text(
                    path, max_chars=CONTENT_MAX_CHARS_PER_FILE,
                    ocr_enabled=False, require_user_root=require_user_root,
                )
                chunks = _slice_text(text)
            except (document_reader.DocumentError, OSError, ValueError):
                failed += 1
                chunks = None
                error = "无法提取内容"
            else:
                error = ""
            with self._lock:
                self._conn.execute("DELETE FROM doc_chunks WHERE path=?", (path,))
                if chunks is None:
                    self._conn.execute(
                        "INSERT INTO doc_state(path, fingerprint, chunks, error) "
                        "VALUES (?, ?, 0, ?) ON CONFLICT(path) DO UPDATE SET "
                        "fingerprint=excluded.fingerprint, chunks=0, error=excluded.error",
                        (path, fingerprint, error),
                    )
                else:
                    self._conn.executemany(
                        "INSERT INTO doc_chunks(path, chunk_index, text) VALUES (?, ?, ?)",
                        [(path, i, chunk) for i, chunk in enumerate(chunks)],
                    )
                    self._conn.execute(
                        "INSERT INTO doc_state(path, fingerprint, chunks, error) "
                        "VALUES (?, ?, ?, '') ON CONFLICT(path) DO UPDATE SET "
                        "fingerprint=excluded.fingerprint, chunks=excluded.chunks, error=''",
                        (path, fingerprint, len(chunks)),
                    )
                    chunks_written += len(chunks)
                    indexed += 1
            self._conn.commit()

        # Prune content rows for files no longer in the metadata index.
        pruned = 0
        with self._lock:
            live = {str(r["path"]) for r in self._conn.execute("SELECT path FROM files")}
            stale = [p for p in states if p not in live]
            for path in stale:
                self._conn.execute("DELETE FROM doc_chunks WHERE path=?", (path,))
                self._conn.execute("DELETE FROM doc_state WHERE path=?", (path,))
                pruned += 1
            self._conn.commit()

        return {
            "candidates": len(candidates),
            "indexed": indexed,
            "failed": failed,
            "skipped": skipped_count,
            "chunks_written": chunks_written,
            "pruned": pruned,
            "limited": len(candidates) > max_files,
        }

    def search_content(self, query="", extension="", days=None, limit=20):
        """Find files by text inside them.  Returns path + matched snippet.

        Falls back to LIKE when FTS5 is unavailable.  Only files still present
        in the metadata index and on disk are returned.
        """
        query = str(query or "").strip()[:200]
        if not query:
            return []
        extension = str(extension or "").strip().lower()
        if extension and not extension.startswith("."):
            extension = "." + extension
        extension = extension[:20]
        limit = max(1, min(30, int(limit or 20)))
        if days is not None:
            try:
                days = max(1, min(3650, int(days)))
            except (TypeError, ValueError):
                days = None

        phrase = _fts_phrase(query)
        fts_clauses = ["doc_fts MATCH ?"]
        like_clauses = ["dc.text LIKE ? ESCAPE '\\'"]
        fts_params = [phrase]
        like_params = ["%" + _escape_like(query) + "%"]
        if extension:
            fts_clauses.append("f.ext=?")
            like_clauses.append("f.ext=?")
            fts_params.append(extension)
            like_params.append(extension)
        if days is not None:
            cutoff = time.time() - days * 86400
            fts_clauses.append("f.mtime>=?")
            like_clauses.append("f.mtime>=?")
            fts_params.append(cutoff)
            like_params.append(cutoff)
        fts_sql = (
            "SELECT doc_fts.path, f.name, f.ext, f.size, f.mtime, doc_fts.text AS snippet "
            "FROM doc_fts JOIN files f ON f.path=doc_fts.path WHERE "
            + " AND ".join(fts_clauses) + " ORDER BY f.mtime DESC LIMIT ?"
        )
        like_sql = (
            "SELECT dc.path, f.name, f.ext, f.size, f.mtime, dc.text AS snippet "
            "FROM doc_chunks dc JOIN files f ON f.path=dc.path WHERE "
            + " AND ".join(like_clauses) + " ORDER BY f.mtime DESC LIMIT ?"
        )
        with self._lock:
            rows = []
            if self._content_fts_enabled:
                try:
                    rows = self._conn.execute(
                        fts_sql, fts_params + [limit * 4]
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []
            if not rows:
                rows = self._conn.execute(
                    like_sql, like_params + [limit * 4]
                ).fetchall()

        results = []
        missing = []
        seen = set()
        for row in rows:
            path = str(row["path"])
            if path in seen:
                continue
            if not os.path.isfile(path):
                missing.append(path)
                continue
            seen.add(path)
            stamp = float(row["mtime"] or 0)
            results.append({
                "name": str(row["name"]),
                "path": path,
                "extension": str(row["ext"]),
                "size": int(row["size"] or 0),
                "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp)) if stamp else "",
                "mtime": stamp,
                "snippet": self._make_snippet(str(row["snippet"] or ""), query),
                "match_type": "content",
            })
            if len(results) >= limit:
                break
        if missing:
            with self._lock:
                # v0.92.0 修复：这两行原来误用 execute() 但传了"元组列表"作参数——
                # sqlite3.Cursor.execute() 的第二个参数必须是单组标量值，不能是一组
                # 元组，只要 missing 非空就必然抛 sqlite3.ProgrammingError，导致本次
                # 检索调用直接失败。改成 executemany()，和上面一行保持一致。
                self._conn.executemany(
                    "DELETE FROM files WHERE path=?", [(p,) for p in missing]
                )
                self._conn.executemany(
                    "DELETE FROM doc_chunks WHERE path=?", [(p,) for p in missing]
                )
                self._conn.executemany(
                    "DELETE FROM doc_state WHERE path=?", [(p,) for p in missing]
                )
                self._conn.commit()
        return results

    @staticmethod
    def _make_snippet(chunk, query, width=180):
        """Center the snippet on the first query occurrence."""
        text = " ".join(str(chunk or "").split())
        if not text:
            return ""
        needle = str(query or "").strip()
        pos = text.lower().find(needle.lower()) if needle else -1
        if pos < 0:
            return text[:width] + ("…" if len(text) > width else "")
        start = max(0, pos - width // 2)
        end = min(len(text), start + width)
        prefix = "…" if start > 0 else ""
        suffix = "…" if end < len(text) else ""
        return prefix + text[start:end] + suffix

    def close(self):
        with self._lock:
            try:
                self._conn.commit()
            finally:
                self._conn.close()
