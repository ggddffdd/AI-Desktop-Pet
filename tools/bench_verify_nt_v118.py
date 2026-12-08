# -*- coding: utf-8 -*-
"""验证两件事：
1) psutil 的 5.5ms/个 是成功调用慢，还是失败抛异常慢。
2) NtQuerySystemInformation 解析出的 CPU 时间与 psutil 是否一致（正确性对照）。

只读实验，不改源文件。
"""
import ctypes
import sys
import time
import pathlib
from ctypes import wintypes

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import psutil  # noqa: E402

ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
SystemProcessInformation = 5


# ---- 1) psutil 成功/失败分别计时 ----
pids = psutil.pids()
ok_t, fail_t, ok_n, fail_n = 0.0, 0.0, 0, 0
for pid in pids:
    t0 = time.perf_counter()
    try:
        psutil.Process(pid).cpu_times()
        ok_t += time.perf_counter() - t0
        ok_n += 1
    except Exception:
        fail_t += time.perf_counter() - t0
        fail_n += 1
print(f"psutil 成功 {ok_n} 个: {ok_t:.3f}s = {ok_t / max(ok_n, 1) * 1000:.2f} ms/个")
print(f"psutil 失败 {fail_n} 个: {fail_t:.3f}s = {fail_t / max(fail_n, 1) * 1000:.2f} ms/个")
print(f"psutil 合计 {ok_t + fail_t:.3f}s")

# ---- 2) NtQuerySystemInformation 解析 ----


class UNICODE_STRING(ctypes.Structure):
    _fields_ = [("Length", wintypes.USHORT),
                ("MaximumLength", wintypes.USHORT),
                ("Buffer", wintypes.LPWSTR)]


class SYSTEM_PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("NextEntryOffset", wintypes.ULONG),
        ("NumberOfThreads", wintypes.ULONG),
        ("WorkingSetPrivateSize", ctypes.c_longlong),
        ("HardFaultCount", wintypes.ULONG),
        ("NumberOfThreadsHighWatermark", wintypes.ULONG),
        ("CycleTime", ctypes.c_ulonglong),
        ("CreateTime", ctypes.c_longlong),
        ("UserTime", ctypes.c_longlong),
        ("KernelTime", ctypes.c_longlong),
        ("ImageName", UNICODE_STRING),
        ("BasePriority", wintypes.LONG),
        ("UniqueProcessId", wintypes.HANDLE),
    ]


def snapshot():
    size = 0x400000
    while True:
        buf = ctypes.create_string_buffer(size)
        ret = wintypes.ULONG(0)
        status = ntdll.NtQuerySystemInformation(
            SystemProcessInformation, buf, size, ctypes.byref(ret))
        if status == 0:
            break
        if status == 0xC0000004 and size < 0x8000000:
            size *= 2
            continue
        raise OSError(f"NtQuerySystemInformation status=0x{status & 0xFFFFFFFF:08X}")
    out = {}
    offset = 0
    base = ctypes.addressof(buf)
    while True:
        spi = SYSTEM_PROCESS_INFORMATION.from_address(base + offset)
        pid = spi.UniqueProcessId or 0
        name = (spi.ImageName.Buffer or "") if spi.ImageName.Length else ""
        out[int(pid)] = {
            "name": name,
            "user": int(spi.UserTime),
            "kernel": int(spi.KernelTime),
        }
        if spi.NextEntryOffset == 0:
            break
        offset += spi.NextEntryOffset
    return out


t0 = time.perf_counter()
snap = snapshot()
dt = time.perf_counter() - t0
print(f"\nNtQuery 快照: {len(snap)} 个进程, {dt:.4f}s")
sample = [v for k, v in list(snap.items())[:5]]
for v in sample:
    print("   ", v)

# ---- 3) 正确性对照：NtQuery 的 user+kernel 与 psutil cpu_times ----
print("\n--- 与 psutil 对照（100ns 单位换算） ---")
checked = mismatch = 0
for pid, rec in list(snap.items()):
    try:
        ct = psutil.Process(pid).cpu_times()
    except Exception:
        continue
    ps_total = (ct.user + ct.system) * 1e7  # 秒 → 100ns
    nt_total = rec["user"] + rec["kernel"]
    checked += 1
    if abs(ps_total - nt_total) > 5e7:  # 容忍 5 秒（两次读取时间差）
        mismatch += 1
        if mismatch <= 5:
            print(f"  差异 pid={pid} {rec['name']}: psutil={ps_total / 1e7:.2f}s "
                  f"nt={nt_total / 1e7:.2f}s")
print(f"对照 {checked} 个进程，差异 >5s 的 {mismatch} 个")
