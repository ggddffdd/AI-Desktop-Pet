# -*- coding: utf-8 -*-
"""定位 _collect_file_index_status 首次 4.27s 的来源：SQL 慢还是读盘冷。

只读实验。
"""
import sys
import time
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import file_index as fi  # noqa: E402

print("=== 连续 4 次 FileIndex().status() ===")
for i in range(4):
    t0 = time.perf_counter()
    idx = fi.FileIndex()
    t_open = time.perf_counter() - t0
    t1 = time.perf_counter()
    st = idx.status()
    t_status = time.perf_counter() - t1
    idx.close()
    print(f"  第{i + 1}次: 构造 {t_open:.3f}s  status() {t_status:.3f}s  "
          f"count={st['indexed_count']}")

print()
print("=== 逐条 SQL 计时（同一连接） ===")
idx = fi.FileIndex()
for sql in ("SELECT COUNT(*) AS n FROM files",
            "SELECT COUNT(*) AS n FROM doc_state",
            "SELECT COUNT(*) AS n FROM doc_chunks"):
    t0 = time.perf_counter()
    try:
        row = idx._conn.execute(sql).fetchone()
        n = row["n"]
    except Exception as exc:  # noqa: BLE001
        n = f"ERR {exc}"
    print(f"  {sql:<42} {time.perf_counter() - t0:.3f}s  -> {n}")
idx.close()

print()
print("=== 库文件大小与表行数 ===")
import os  # noqa: E402

idx = fi.FileIndex()
p = idx.path
print(f"  库路径: {p}")
print(f"  库大小: {os.path.getsize(p) / 1024 / 1024:.1f} MB")
idx.close()
