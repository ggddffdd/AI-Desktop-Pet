# -*- coding: utf-8 -*-
"""判断 per-process 8.8ms 的瓶颈在哪一层：psutil 包装 vs 系统 API 本身。

对比：
  A) psutil.Process.cpu_times()
  B) ctypes 直接 OpenProcess + GetProcessTimes + CloseHandle
  C) ctypes NtQuerySystemInformation(SystemProcessInformation) 一次拿全量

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

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
ntdll = ctypes.WinDLL("ntdll", use_last_error=True)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SystemProcessInformation = 5

kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

FILETIME = wintypes.FILETIME


class PROCESS_TIMES(ctypes.Structure):
    _fields_ = [
        ("CreationTime", FILETIME),
        ("ExitTime", FILETIME),
        ("KernelTime", FILETIME),
        ("UserTime", FILETIME),
    ]


pids = psutil.pids()[:120]
print(f"样本进程数: {len(pids)}")

# A) psutil
t0 = time.perf_counter()
for pid in pids:
    try:
        psutil.Process(pid).cpu_times()
    except Exception:
        pass
dt_a = time.perf_counter() - t0
print(f"A) psutil cpu_times          {dt_a:.3f}s  = {dt_a / len(pids) * 1000:.2f} ms/个")

# B) ctypes OpenProcess + GetProcessTimes
t0 = time.perf_counter()
ok = 0
for pid in pids:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        continue
    pt = PROCESS_TIMES()
    if kernel32.GetProcessTimes(
        h, ctypes.byref(pt.CreationTime), ctypes.byref(pt.ExitTime),
        ctypes.byref(pt.KernelTime), ctypes.byref(pt.UserTime),
    ):
        ok += 1
    kernel32.CloseHandle(h)
dt_b = time.perf_counter() - t0
print(f"B) ctypes GetProcessTimes    {dt_b:.3f}s  = {dt_b / len(pids) * 1000:.2f} ms/个  (成功 {ok})")


# C) NtQuerySystemInformation 全量
def query_all_process_times():
    buf_size = 0x400000
    while True:
        buf = ctypes.create_string_buffer(buf_size)
        ret_len = wintypes.ULONG(0)
        status = ntdll.NtQuerySystemInformation(
            SystemProcessInformation, buf, buf_size, ctypes.byref(ret_len)
        )
        if status == 0:
            break
        if status == 0xC0000004:  # STATUS_INFO_LENGTH_MISMATCH
            buf_size *= 2
            if buf_size > 0x4000000:
                return None, 0
            continue
        return None, 0
    return buf, ret_len.value


t0 = time.perf_counter()
buf, length = query_all_process_times()
dt_c = time.perf_counter() - t0
print(f"C) NtQuerySystemInformation  {dt_c:.3f}s  全量一次调用"
      f"  (buf={length} 字节)" if buf else "C) 失败")
