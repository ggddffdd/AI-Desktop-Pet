# -*- coding: utf-8 -*-
"""体检各段耗时实测（v1.0.18 提速前基线）。

只读：只调用 environment / maintenance_health 的采集函数，不写任何状态。
"""
import sys
import time
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import environment  # noqa: E402


def timed(label, fn):
    t0 = time.perf_counter()
    try:
        fn()
        err = None
    except Exception as exc:  # noqa: BLE001
        err = f"{type(exc).__name__}: {exc}"
    dt = time.perf_counter() - t0
    print(f"{label:<28} {dt:7.3f}s  {err or ''}")
    return dt


print("=== environment 各采集函数耗时 ===")
timed("cpu_detail(0.3)", lambda: environment.cpu_detail(interval=0.3))
timed("memory_usage", environment.memory_usage)
timed("disk_info", environment.disk_info)
timed("process_count", environment.process_count)
timed("top_processes(5,0.25)", lambda: environment.top_processes(5, interval=0.25))
timed("startup_count", environment.startup_count)
timed("network_status", environment.network_status)
timed("uptime", environment.uptime)
timed("recent_fault_events", lambda: environment.recent_fault_events(hours=24, limit=15))
timed("disk_usage_attribution", environment.disk_usage_attribution)
timed("recycle_bin_usage", environment.recycle_bin_usage)
timed("internet_reachability", environment.internet_reachability)

print()
print("=== collect() 整体 ===")
from app import maintenance_health  # noqa: E402

for i in range(2):
    t0 = time.perf_counter()
    signals, errors = maintenance_health.collect()
    dt = time.perf_counter() - t0
    print(f"collect() 第{i + 1}次: {dt:.3f}s  errors={errors}")

print()
print("=== 进程规模 ===")
import psutil  # noqa: E402

t0 = time.perf_counter()
procs = list(psutil.process_iter(["pid", "name"]))
print(f"process_iter 拿到 {len(procs)} 个进程, 耗时 {time.perf_counter() - t0:.3f}s")
