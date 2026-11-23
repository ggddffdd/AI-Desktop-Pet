"""Read-only metadata index for a few user folders.

The index intentionally stores only path/name/extension/size/mtime. It never
reads file contents, never follows reparse points, and only scans the user's
Desktop, Documents and Downloads by default. Search results are local paths
that can be shown to the user or sent to the configured model only when the
user explicitly asks to find a file.

SQLite FTS5 is used for substring search when available (trigram tokenizer);
older SQLite builds transparently fall back to LIKE.  FTS rows contain only
the same metadata, never document text.
"""
import os
import sqlite3
import threading
import time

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
        with self._lock:
            self._conn.executescript(SCHEMA)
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
        return {
            "indexed_count": int(count),
            "last_scan": float(self._meta("last_scan", "0") or 0),
            "roots": self._meta("roots", "").split("\n") if self._meta("roots", "") else [],
            "database": self.path,
            "fts5": bool(self._fts_enabled),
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

    def close(self):
        with self._lock:
            try:
                self._conn.commit()
            finally:
                self._conn.close()
