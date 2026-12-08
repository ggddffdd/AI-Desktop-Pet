# -*- coding: utf-8 -*-
"""细分定位：top_processes 的 2~5s 到底花在哪一步。

只读实验，不改源文件。
"""
import sys
import time
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import psutil  # noqa: E402

t0 = time.perf_counter()
procs = list(psutil.process_iter(["pid", "name"]))
print(f"1. process_iter(['pid','name'])  {len(procs)} 个   {time.perf_counter() - t0:.3f}s")

t0 = time.perf_counter()
for p in procs:
    try:
        p.cpu_percent(interval=None)
    except Exception:
        pass
print(f"2. 建基线（cpu_percent × {len(procs)}）        {time.perf_counter() - t0:.3f}s")

time.sleep(0.25)

t0 = time.perf_counter()
for p in procs:
    try:
        p.cpu_percent(interval=None)
    except Exception:
        pass
print(f"3. 采样（cpu_percent × {len(procs)}）          {time.perf_counter() - t0:.3f}s")

print()
print("--- 单进程调用成本 ---")
sample = procs[:60]
t0 = time.perf_counter()
for p in sample:
    try:
        p.cpu_percent(interval=None)
    except Exception:
        pass
dt = time.perf_counter() - t0
print(f"cpu_percent  {len(sample)} 个 → {dt:.3f}s  = {dt / len(sample) * 1000:.2f} ms/个")

t0 = time.perf_counter()
for p in sample:
    try:
        p.cpu_times()
    except Exception:
        pass
dt = time.perf_counter() - t0
print(f"cpu_times    {len(sample)} 个 → {dt:.3f}s  = {dt / len(sample) * 1000:.2f} ms/个")

t0 = time.perf_counter()
for p in sample:
    try:
        p.cpu_times()
    except Exception:
        pass
dt = time.perf_counter() - t0
print(f"cpu_times(二次,句柄已缓存) {len(sample)} 个 → {dt:.3f}s  = {dt / len(sample) * 1000:.2f} ms/个")

print()
print("--- 按名字分类统计进程数 ---")
buckets = {}
for p in procs:
    try:
        name = (p.info["name"] or "?").lower()
    except Exception:
        name = "?"
    key = "svchost" if name.startswith("svchost") else (
        "conhost" if name.startswith("conhost") else (
            "system-ish" if name in (
                "system", "smss.exe", "csrss.exe", "wininit.exe", "services.exe",
                "lsass.exe", "winlogon.exe", "fontdrvhost.exe", "dwm.exe",
                "spoolsv.exe", "searchindexer.exe", "runtimebroker.exe",
                "sihost.exe", "taskhostw.exe", "registry", "memcompression",
            ) else "other"))
    buckets[key] = buckets.get(key, 0) + 1
for k, v in sorted(buckets.items(), key=lambda x: -x[1]):
    print(f"  {k:<14} {v}")
