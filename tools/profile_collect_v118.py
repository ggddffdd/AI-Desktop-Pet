# -*- coding: utf-8 -*-
"""给 collect() 内部打点：找出单测合计 7.4s 与整体 10~16s 之间的差额来源。

做法：monkeypatch environment / maintenance_health 上的采集函数，记录真实耗时。
只读，不改任何源文件，跑完自动还原。
"""
import sys
import time
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import environment, maintenance_health  # noqa: E402

records = []


def wrap(module, name):
    original = getattr(module, name)

    def wrapper(*args, **kwargs):
        t0 = time.perf_counter()
        try:
            return original(*args, **kwargs)
        finally:
            records.append((name, time.perf_counter() - t0))

    setattr(module, name, wrapper)
    return original


TARGETS = [
    "cpu_detail", "memory_usage", "disk_info", "process_count",
    "top_processes", "startup_count", "network_status", "uptime",
    "recent_fault_events", "disk_usage_attribution", "recycle_bin_usage",
    "internet_reachability",
]
originals = {n: wrap(environment, n) for n in TARGETS}
orig_fi = wrap(maintenance_health, "_collect_file_index_status")

for run in range(2):
    records.clear()
    t0 = time.perf_counter()
    signals, errors = maintenance_health.collect()
    total = time.perf_counter() - t0
    print(f"\n=== collect() 第{run + 1}次  总计 {total:.3f}s  errors={errors} ===")
    for name, dt in sorted(records, key=lambda x: -x[1]):
        print(f"  {name:<28} {dt:7.3f}s")
    accounted = sum(dt for _, dt in records)
    print(f"  {'已打点合计':<26} {accounted:7.3f}s")
    print(f"  {'未打点差额':<26} {total - accounted:7.3f}s")

for n, o in originals.items():
    setattr(environment, n, o)
maintenance_health._collect_file_index_status = orig_fi
