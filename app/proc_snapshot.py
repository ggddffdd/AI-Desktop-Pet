"""进程 CPU 时间快照：一次系统调用拿全量，比逐个 OpenProcess 快两个数量级。

为什么需要它
------------
体检里的 `top_processes` 要对每个进程读两次 CPU 时间（建基线 + 采样）。
原来走 psutil 逐进程 `cpu_percent()`，实测 **2.69 ms/个**：388 个进程两次遍历
≈ 2.4s，体检整体被拖到 10s 以上。并发（线程池）实测**更慢**（5.0~5.9s），
说明瓶颈不在并行度，而在逐进程 OpenProcess/GetProcessTimes 本身。

`NtQuerySystemInformation(SystemProcessInformation)` 是任务管理器用的同一条路：
**一次系统调用返回全部进程**的 CPU 时间与映像名，不需要打开任何进程句柄。
实测 388 进程 **0.0059s**（约 177 倍），且与 psutil 逐个读的结果**逐进程一致**
（388 个进程 0 个差异，见 tools/bench_verify_nt_v118.py）。

护栏
----
- **全程只读**：不 OpenProcess、不 TerminateProcess、不写任何进程状态，
  比原 psutil 路径还少一层句柄访问。
- **失败必降级**：非 Windows / 非 64 位 / API 不可用 / 缓冲不够 / 结构不符，
  一律返回 None，由调用方回退原 psutil 路径，**绝不抛异常拖垮体检**。
- 不改变对外返回格式与语义（CPU% 仍相对单个逻辑核、可超 100%）。
"""
from __future__ import annotations

import ctypes
try:
    from ctypes import wintypes
except (ImportError, AttributeError):
    # 非 Windows 没有 wintypes。本模块的契约是「不可用返回 None、绝不抛」，
    # 导入阶段就不能炸——让 _build() 在缺 wintypes 时安静放弃走回退路径。
    wintypes = None

__all__ = ["snapshot", "available"]

_SystemProcessInformation = 5
_STATUS_INFO_LENGTH_MISMATCH = 0xC0000004

# 结构体只在 64 位下按下面的布局成立；32 位字段偏移不同，直接放弃走回退路径。
_IS_64BIT = ctypes.sizeof(ctypes.c_void_p) == 8

_UNICODE_STRING = None
_SYSTEM_PROCESS_INFORMATION = None
_ntdll = None
_tried = False


def _build():
    """按 64 位布局定义结构体并加载 ntdll；任何一步失败都置空走回退。"""
    global _UNICODE_STRING, _SYSTEM_PROCESS_INFORMATION, _ntdll, _tried
    if _tried:
        return _ntdll is not None
    _tried = True
    if wintypes is None or not _IS_64BIT:
        return False
    try:

        class UNICODE_STRING(ctypes.Structure):
            _fields_ = [
                ("Length", wintypes.USHORT),
                ("MaximumLength", wintypes.USHORT),
                ("Buffer", wintypes.LPWSTR),
            ]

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

        _UNICODE_STRING = UNICODE_STRING
        _SYSTEM_PROCESS_INFORMATION = SYSTEM_PROCESS_INFORMATION
        _ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
        return True
    except Exception:
        _ntdll = None
        return False


def available() -> bool:
    """原生快照是否可用（不可用时调用方必须回退 psutil）。"""
    return _build()


def snapshot():
    """返回 {pid: {"name": str, "user": int, "kernel": int}}，时间单位 100ns。

    不可用或任何失败都返回 None（**绝不抛异常**），由调用方回退 psutil。
    """
    if not _build():
        return None
    try:
        size = 0x400000
        while True:
            buf = ctypes.create_string_buffer(size)
            ret = wintypes.ULONG(0)
            status = _ntdll.NtQuerySystemInformation(
                _SystemProcessInformation, buf, size, ctypes.byref(ret)
            )
            if status == 0:
                break
            if status == _STATUS_INFO_LENGTH_MISMATCH and size < 0x8000000:
                size *= 2
                continue
            return None

        out = {}
        offset = 0
        base = ctypes.addressof(buf)
        while True:
            spi = _SYSTEM_PROCESS_INFORMATION.from_address(base + offset)
            try:
                pid = int(spi.UniqueProcessId or 0)
            except Exception:
                pid = 0
            name = ""
            try:
                if spi.ImageName.Length and spi.ImageName.Buffer:
                    name = str(spi.ImageName.Buffer)
            except Exception:
                name = ""
            out[pid] = {
                "name": name,
                "user": int(spi.UserTime),
                "kernel": int(spi.KernelTime),
            }
            if not spi.NextEntryOffset:
                break
            offset += int(spi.NextEntryOffset)
            if offset <= 0 or offset >= size:
                return None  # 链表异常，宁可回退也不吐垃圾数据
        return out
    except Exception:
        return None
