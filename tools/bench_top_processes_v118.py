# -*- coding: utf-8 -*-
"""top_processes 提速实验：串行 vs 线程池并发读取。

现状：interval 只 0.25s，但 393 个进程要遍历两次（建基线 + 采样），
Windows 上每次都要 OpenProcess/GetProcessTimes，实测 2.0~5.7s。

本实验只读，不改源文件；比较三种方案的真实耗时与结果一致性。
"""
import sys
import time
import pathlib
from concurrent.futures import ThreadPoolExecutor

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import psutil  # noqa: E402

EXCLUDE = ("system idle process", "idle")
INTERVAL = 0.25


def serial(n=5):
    procs = list(psutil.process_iter(["pid", "name"]))
    for p in procs:
        try:
            p.cpu_percent(interval=None)
        except Exception:
            pass
    time.sleep(INTERVAL)
    scored = []
    for p in procs:
        try:
            name = p.info["name"] or ""
            if name.lower() in EXCLUDE:
                continue
            cpu = p.cpu_percent(interval=None)
            if cpu and cpu > 0:
                scored.append((name, round(cpu, 1)))
        except Exception:
            continue
    scored.sort(key=lambda x: x[1], reverse=True)
    return scored[:n]


def threaded(workers, n=5):
    procs = list(psutil.process_iter(["pid", "name"]))

    def prime(p):
        try:
            p.cpu_percent(interval=None)
        except Exception:
            pass

    def sample(p):
        try:
            name = p.info["name"] or ""
            if name.lower() in EXCLUDE:
                return None
            cpu = p.cpu_percent(interval=None)
            if cpu and cpu > 0:
                return (name, round(cpu, 1))
        except Exception:
            return None
        return None

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(prime, procs))
        time.sleep(INTERVAL)
        scored = [r for r in ex.map(sample, procs) if r]
    scored.sort(key=lambda x: x[1], reverse=True)
    return scored[:n]


def bench(label, fn, rounds=3):
    times = []
    result = None
    for _ in range(rounds):
        t0 = time.perf_counter()
        result = fn()
        times.append(time.perf_counter() - t0)
    print(f"{label:<22} " + "  ".join(f"{t:6.3f}s" for t in times)
          + f"   最快 {min(times):.3f}s   结果={result[:3] if result else result}")
    return min(times), result


print("=== 串行（现状） ===")
bench("serial", serial)
print()
print("=== 线程池并发 ===")
for w in (4, 8, 16, 32):
    bench(f"threaded({w})", lambda w=w: threaded(w))
