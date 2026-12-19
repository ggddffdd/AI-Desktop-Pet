"""环境感知：精准读取系统状态，注入 AI 对话上下文。

这是"深度融合 Windows / 把电脑打造成 AI 电脑"的核心基础之一——
让 AI 实时知道用户此刻在用什么、电脑忙不忙、内存够不够。

设计原则：
- 数据要准：CPU 用真实时间窗口采样，不用 interval=None 的失真值。
- 只按明确请求读取系统状态、自启项摘要和精简故障事件；不执行启动项、不读完整命令参数/事件日志。仅在用户明确请求页面理解时捕获前台窗口，不记录键盘；清理扫描限定用户临时目录并等待确认。
- 全程容错：任何读取失败都降级，绝不让环境感知拖垮对话。
"""
import base64
import datetime
import hashlib
import io
import ipaddress
import os
import platform
import re
import stat
import time

try:
    import win32gui
    import win32process
    _WIN = True
except ImportError:
    _WIN = False

# psutil 是跨平台库，非 Windows 上通常也能装成功。它不能跟 win32 捆在同一个
# try 块里——否则 win32gui 先抛 ImportError 会连带跳过 psutil，模块上连这个
# 名字都没有，磁盘相关判据在打桩时就 AttributeError 而无法真实执行。
# 这里单独导入并保证名字一定绑定（装不上置 None），_WIN 语义不变。
try:
    import psutil
except ImportError:
    psutil = None

_cleanup_preview = None


def _temp_candidates(min_age_days=7, limit=10000):
    """Collect old regular files from the current user's LocalAppData Temp only."""
    profile = os.path.realpath(os.path.expanduser("~"))
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise RuntimeError("无法确认当前用户的本地应用数据目录")
    requested_root = os.path.abspath(os.path.join(local_app_data, "Temp"))
    root_info = os.lstat(requested_root)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if os.path.islink(requested_root) or getattr(root_info, "st_file_attributes", 0) & reparse_flag:
        raise RuntimeError("用户临时目录是链接或重解析点，已拒绝扫描")
    root = os.path.realpath(requested_root)
    try:
        if os.path.commonpath((profile, root)).casefold() != profile.casefold() or root.casefold() == profile.casefold():
            raise RuntimeError("临时目录不在当前用户目录中，已拒绝扫描")
    except ValueError as exc:
        raise RuntimeError("临时目录不在当前用户目录中，已拒绝扫描") from exc
    if not os.path.isdir(root) or os.path.islink(root):
        raise RuntimeError("当前用户临时目录不存在或不是普通目录")

    cutoff = time.time() - min_age_days * 86400
    candidates = []
    truncated = False
    for current, dirs, files in os.walk(root, topdown=True, followlinks=False):
        safe_dirs = []
        for name in dirs:
            path = os.path.join(current, name)
            try:
                info = os.lstat(path)
                if not os.path.islink(path) and not (getattr(info, "st_file_attributes", 0) & reparse_flag):
                    safe_dirs.append(name)
            except OSError:
                continue
        dirs[:] = sorted(safe_dirs, key=str.casefold)
        files.sort(key=str.casefold)
        for name in files:
            path = os.path.join(current, name)
            try:
                info = os.lstat(path)
                if not stat.S_ISREG(info.st_mode) or os.path.islink(path):
                    continue
                if getattr(info, "st_file_attributes", 0) & reparse_flag or info.st_mtime > cutoff:
                    continue
                candidates.append({
                    "path": path,
                    "size": info.st_size,
                    "mtime_ns": info.st_mtime_ns,
                    "device": info.st_dev,
                    "file_id": info.st_ino,
                })
                if len(candidates) >= limit:
                    truncated = True
                    break
            except OSError:
                continue
        if truncated:
            break
    return root, candidates, truncated


def scan_temp_cleanup():
    """Preview cleanup candidates without exposing paths or deleting anything."""
    global _cleanup_preview
    root, candidates, truncated = _temp_candidates()
    _cleanup_preview = {
        "root": root,
        "files": candidates,
        "scanned_at": time.monotonic(),
        "truncated": truncated,
    }
    return {
        "scope": "当前 Windows 用户的 LocalAppData\\Temp",
        "age_threshold_days": 7,
        "candidate_file_count": len(candidates),
        "candidate_size_mb": round(sum(item["size"] for item in candidates) / (1024 ** 2), 1),
        "scan_truncated": truncated,
        "note": "只统计超过 7 天的普通文件；不会触碰下载、文档、系统目录、链接或目录，也没有删除任何内容。",
    }


def confirmed_temp_cleanup_manifest():
    """Return a recent scan manifest; execution rechecks each file before deletion."""
    preview = _cleanup_preview
    if not preview or time.monotonic() - preview["scanned_at"] > 300:
        raise RuntimeError("请先重新扫描临时文件，再请求清理")
    if preview["truncated"]:
        raise RuntimeError("候选文件超过安全扫描上限；本次不执行批量清理")
    return {"root": preview["root"], "files": list(preview["files"])}


# v1.0.14：磁盘占用归因（只读、零副作用）。
# 与 scan_temp_cleanup 的本质区别：那个会写 _cleanup_preview 全局、武装清理清单，
# 体检调用它等于"体检顺手把删除清单备好"，违反"体检只读"的判据。
# 这里只做体积统计，绝不写任何全局状态、绝不返回可执行路径清单、绝不删除。
_DISK_ATTRIBUTION_MAX_DEPTH = 2
_DISK_ATTRIBUTION_TIME_BUDGET = 3.0
_DISK_ATTRIBUTION_TOP_N = 5

# v1.0.17 联网可达性探测：目标写死，不接受调用方传 host（防内网扫描）。
_REACHABILITY_DOMAIN = "www.baidu.com"
_REACHABILITY_TIMEOUT = 4.0


def _dir_size_limited(root, *, max_depth, deadline, max_entries=200000):
    """统计目录体积（字节）。限深度、限时间、限条目数；不跟随链接、不写任何状态。"""
    total = 0
    entries = 0
    truncated = False
    root_depth = root.rstrip(os.sep).count(os.sep)
    for current, dirs, files in os.walk(root, topdown=True, followlinks=False):
        if time.monotonic() > deadline:
            truncated = True
            break
        if current.rstrip(os.sep).count(os.sep) - root_depth >= max_depth:
            dirs[:] = []
        for name in files:
            entries += 1
            if entries > max_entries:
                truncated = True
                break
            try:
                info = os.lstat(os.path.join(current, name))
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
        if truncated:
            break
    return total, truncated


def recycle_bin_usage(*, time_budget=_DISK_ATTRIBUTION_TIME_BUDGET,
                      max_depth=_DISK_ATTRIBUTION_MAX_DEPTH):
    """回收站占用体积：只读统计，不清空、不删除、不武装任何清单。

    v1.0.17：体检原来把回收站标成 ``not_inspected``，但 v1.0.14 的归因其实已经
    算过它——只是那段逻辑绑在「磁盘吃紧才跑」的归因里。抽成独立函数，体检随时
    能查，且仍然是纯统计。

    返回 ``{"size_gb": float|None, "truncated": bool, "drives": [...]}``；
    任何一段失败降级为 ``size_gb=None`` 并记进 ``errors``，绝不让它拖垮体检。
    数值是近似值（限深度/限时间），**不等于清空后可释放的空间**。
    """
    errors: list[str] = []
    deadline = time.monotonic() + max(0.2, float(time_budget))
    candidates: list[str] = []
    try:
        for part in psutil.disk_partitions():
            if "fixed" in part.opts.lower():
                candidates.append(part.mountpoint)
    except Exception:
        errors.append("partitions")

    total = 0
    truncated_any = False
    drives: list[dict] = []
    for base in candidates:
        if time.monotonic() > deadline:
            errors.append("time_budget")
            break
        try:
            rb = os.path.join(base, "$Recycle.Bin")
            if not os.path.isdir(rb) or os.path.islink(rb):
                continue
            size, truncated = _dir_size_limited(
                rb, max_depth=max_depth, deadline=deadline)
            truncated_any = truncated_any or truncated
            total += size
            drives.append({
                "drive": base.rstrip(os.sep),
                "size_gb": round(size / (1024 ** 3), 2),
                "truncated": truncated,
            })
        except Exception:
            errors.append("recycle:" + str(base))

    return {
        "read_only": True,
        "emptied": False,
        "armed_cleanup": False,
        "size_gb": round(total / (1024 ** 3), 2) if not errors or drives else None,
        "truncated": truncated_any,
        "drives": drives,
        "errors": sorted(set(errors)),
        "note": "只统计体积，未清空回收站、未删除任何文件；限深度/限时间，"
                "数值是近似值，不等于清空后可释放的空间。",
    }


def disk_usage_attribution(drive=None, *, top_n=_DISK_ATTRIBUTION_TOP_N,
                           time_budget=_DISK_ATTRIBUTION_TIME_BUDGET,
                           max_depth=_DISK_ATTRIBUTION_MAX_DEPTH):
    """磁盘占用归因：谁占了多少空间。只读统计，不清理、不武装清单。

    返回各一级目录体积 Top N + 用户临时目录容量 + 回收站容量。
    任何一段失败都降级为 None 并记进 errors，绝不让归因拖垮体检。
    """
    errors: list[str] = []
    sections: list[dict] = []
    deadline = time.monotonic() + max(0.2, float(time_budget))

    if drive:
        candidates = [os.path.abspath(drive + os.sep)]
    else:
        candidates = []
        try:
            for part in psutil.disk_partitions():
                if "fixed" in part.opts.lower():
                    candidates.append(part.mountpoint)
        except Exception:
            errors.append("partitions")

    for base in candidates:
        if time.monotonic() > deadline:
            errors.append("time_budget")
            break
        try:
            children = []
            for name in os.listdir(base):
                path = os.path.join(base, name)
                try:
                    info = os.lstat(path)
                except OSError:
                    continue
                if not stat.S_ISDIR(info.st_mode) or os.path.islink(path):
                    continue
                size, truncated = _dir_size_limited(
                    path, max_depth=max_depth, deadline=deadline)
                children.append({
                    "name": name,
                    "path": path,
                    "size_gb": round(size / (1024 ** 3), 2),
                    "truncated": truncated,
                })
            children.sort(key=lambda item: item["size_gb"], reverse=True)
            sections.append({
                "drive": base.rstrip(os.sep),
                "top_dirs": children[:max(1, int(top_n))],
                "scanned_depth": max_depth,
            })
        except Exception:
            errors.append("dirs:" + str(base))

    temp_mb = None
    try:
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            temp_root = os.path.join(local_app_data, "Temp")
            if os.path.isdir(temp_root) and not os.path.islink(temp_root):
                size, truncated = _dir_size_limited(
                    temp_root, max_depth=max_depth, deadline=deadline)
                temp_mb = {
                    "size_mb": round(size / (1024 ** 2), 1),
                    "truncated": truncated,
                }
    except Exception:
        errors.append("temp")

    recycle_gb = None
    try:
        total = 0
        for base in candidates:
            rb = os.path.join(base, "$Recycle.Bin")
            if os.path.isdir(rb):
                size, _truncated = _dir_size_limited(
                    rb, max_depth=max_depth, deadline=deadline)
                total += size
        recycle_gb = round(total / (1024 ** 3), 2)
    except Exception:
        errors.append("recycle_bin")

    return {
        "read_only": True,
        "deleted": False,
        "armed_cleanup": False,
        "sections": sections,
        "user_temp": temp_mb,
        "recycle_bin_gb": recycle_gb,
        "errors": sorted(set(errors)),
        "note": "只统计体积，未删除任何文件、未生成可执行清理清单；扫描受限深度/时间，"
                "数值是近似值，不等于可释放空间。",
    }


def foreground_app():
    """返回 (窗口标题, 进程名, 进程号)。v1.0.30：活动时间线用它分辨是不是自己。

    只读取公开信息，不抓屏、不记录输入；拿不到 pid 时返回 0。
    """
    if not _WIN:
        return "", "", 0
    title, proc_name, pid_value = "", "", 0
    try:
        hwnd = win32gui.GetForegroundWindow()
        title = win32gui.GetWindowText(hwnd) or ""
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        pid_value = int(pid or 0)
        if pid_value:
            try:
                proc_name = psutil.Process(pid_value).name()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
    except Exception:
        pass
    return title, proc_name, pid_value


def foreground_info():
    """返回 (窗口标题, 进程名)。只读取公开信息，不抓屏、不记录输入。"""
    title, proc_name, _pid = foreground_app()
    return title, proc_name


def foreground_title_and_pid():
    """轻量取 (前台窗口标题, 进程号)：不查进程名，供 800ms 轮询记住前台用。"""
    if not _WIN:
        return "", 0
    try:
        hwnd = win32gui.GetForegroundWindow()
        title = win32gui.GetWindowText(hwnd) or ""
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        return title, int(pid or 0)
    except Exception:
        return "", 0


def _capture_window_data_url(hwnd):
    """Capture the foreground client's visible pixels in memory, masking our overlays."""
    from PIL import ImageDraw, ImageGrab

    client = win32gui.GetClientRect(hwnd)
    left, top = win32gui.ClientToScreen(hwnd, (client[0], client[1]))
    right, bottom = win32gui.ClientToScreen(hwnd, (client[2], client[3]))
    if right <= left or bottom <= top:
        raise RuntimeError("前台窗口没有可截图的可见区域")
    image = ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True).convert("RGB")

    overlays = []
    own_pid = os.getpid()
    def collect_overlay(candidate, _):
        try:
            if candidate != hwnd and win32gui.IsWindowVisible(candidate):
                _, candidate_pid = win32process.GetWindowThreadProcessId(candidate)
                if candidate_pid == own_pid:
                    overlays.append(win32gui.GetWindowRect(candidate))
        except Exception:
            pass
        return True
    win32gui.EnumWindows(collect_overlay, None)
    painter = ImageDraw.Draw(image)
    for x1, y1, x2, y2 in overlays:
        x1, y1 = max(x1, left), max(y1, top)
        x2, y2 = min(x2, right), min(y2, bottom)
        if x2 > x1 and y2 > y1:
            painter.rectangle((x1 - left, y1 - top, x2 - left, y2 - top), fill=(48, 48, 52))

    image.thumbnail((2048, 2048))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=82, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def observe_screen():
    """主动截取前台窗口可见区域，返回给模型做视觉观察。

    这是动作后观察循环的核心工具：模型在没有截图证据的动作（如
    send_hotkey、open_app、window_control）之后调用它，把「当前屏幕
    实际长什么样」作为视觉输入送回模型，让模型基于真实观察决定下一步，
    而不是按初始计划盲跑。

    安全边界：
    - 只截前台窗口客户区，复用 _capture_window_data_url（掩蔽小伴自身浮层）
    - 前台是小伴自己的窗口时拒绝，防止自指截图循环
    - 截图仅内存处理，不落盘、不单独联网
    - 失败时明确报错，绝不编造屏幕内容
    """
    if not _WIN:
        raise RuntimeError("Windows 截图当前不可用")
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd or not win32gui.IsWindow(hwnd):
        raise RuntimeError("没有可观察的前台窗口")
    _, foreground_pid = win32process.GetWindowThreadProcessId(hwnd)
    if foreground_pid == os.getpid():
        raise RuntimeError("当前前台是小伴自己的窗口；请把目标软件切到前台后再观察")
    try:
        image_url = _capture_window_data_url(hwnd)
    except Exception as exc:
        raise RuntimeError(f"前台窗口截图失败：{type(exc).__name__}") from exc
    title, proc_name = foreground_info()
    return {
        "window_title": title[:300],
        "process_name": proc_name,
        "note": "已截取前台窗口可见区域；请基于画面内容决定下一步，不要假设操作已生效。",
        "_vision_image_url": image_url,
    }


def active_window_text(limit=12000):
    """Read accessible, non-editable text from the foreground app via Windows UIA."""
    import os
    import pythoncom

    pythoncom.CoInitialize()
    try:
        from pywinauto import Desktop

        if not _WIN:
            raise RuntimeError("Windows UI Automation 当前不可用")
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd or not win32gui.IsWindow(hwnd):
            raise RuntimeError("没有可读取的前台窗口，请先让目标应用处于前台")
        _, foreground_pid = win32process.GetWindowThreadProcessId(hwnd)
        if foreground_pid == os.getpid():
            raise RuntimeError("当前前台是小伴窗口，请先切换到需要分析的应用")
        desktop = Desktop(backend="uia")
        last_error = None
        window = None
        for _ in range(3):
            try:
                window = desktop.window(handle=hwnd).wrapper_object()
                break
            except Exception as exc:
                last_error = exc
                time.sleep(0.12)
        if window is None:
            raise RuntimeError("前台应用暂时拒绝 Windows UI Automation 读取，请保持目标窗口在前台后重试") from last_error
        title = (window.window_text() or "").strip()[:300]
        if not title:
            raise RuntimeError("当前活动窗口没有可读取的标题")

        readable_types = {
            "Document", "Text", "Hyperlink", "ListItem", "TreeItem",
            "DataItem", "TabItem", "Button", "MenuItem", "CheckBox",
            "RadioButton", "StatusBar",
        }
        collected = []
        seen = set()
        semantic_controls = 0
        try:
            controls = window.descendants(depth=10)
        except Exception:
            # Some Electron/Chromium UIA providers fail while enumerating the tree.
            # Keep the title and continue to the screenshot fallback below.
            controls = []
        for control in controls[:350]:
            try:
                element = control.element_info
                control_type = element.control_type
                if control_type not in readable_types or not element.visible:
                    continue
                text = element.rich_text if control_type == "Document" else element.name
                text = " ".join((text or "").split())
                if not text or text in seen:
                    continue
                seen.add(text)
                collected.append(text)
                if control_type in {"Document", "Text", "Hyperlink", "ListItem", "TreeItem", "DataItem"}:
                    semantic_controls += 1
                if sum(len(item) + 1 for item in collected) >= limit:
                    break
            except Exception:
                continue

        content = "\n".join(collected)[:limit]
        result = {
            "window_title": title,
            "process_name": foreground_info()[1],
            "accessible_text": content or "（UI Automation 未提供可读正文）",
            "truncated": sum(len(item) + 1 for item in collected) > limit,
        }
        if len(content) < 1200 or semantic_controls < 3:
            result["visual_note"] = "可访问正文不足，已附加前台窗口可见截图供视觉分析。"
            try:
                result["_vision_image_url"] = _capture_window_data_url(hwnd)
            except Exception as exc:
                result["visual_note"] = f"截图后备读取失败：{type(exc).__name__}；已返回当前可读取的界面文字。"
        return result
    finally:
        pythoncom.CoUninitialize()


def cpu_usage(interval=0.5):
    """全系统 CPU 占用率（0-100 的整数）。

    关键：psutil.cpu_percent(interval=None) 第一次调用返回 0.0（失真），
    且返回的是"自上次调用以来"的值——每次对话才调一次时完全不准。
    这里用 interval=0.5 做一次真实采样，拿到的是这 0.5 秒窗口的真实占用。
    """
    if not _WIN:
        return None
    try:
        return int(round(psutil.cpu_percent(interval=interval)))
    except Exception:
        return None


def cpu_detail(interval=0.5):
    """返回 (总占用%, 逻辑核心数)。一次采样同时拿两个值。"""
    if not _WIN:
        return None, None
    try:
        total = int(round(psutil.cpu_percent(interval=interval)))
        return total, psutil.cpu_count(logical=True)
    except Exception:
        return None, None


def memory_usage():
    """返回 dict：物理内存占用率、已用 GB、总量 GB。"""
    if not _WIN:
        return None
    try:
        vm = psutil.virtual_memory()
        return {
            "percent": int(round(vm.percent)),
            "used_gb": round(vm.used / (1024 ** 3), 1),
            "total_gb": round(vm.total / (1024 ** 3), 1),
        }
    except Exception:
        return None


def uptime():
    """系统开机时长，返回 'X天Y小时' 形式。"""
    if not _WIN:
        return None
    try:
        secs = int(time.time() - psutil.boot_time())
        days, rem = divmod(secs, 86400)
        hours, _ = divmod(rem, 3600)
        if days:
            return f"{days}天{hours}小时"
        return f"{hours}小时{rem // 60 % 60}分"
    except Exception:
        return None


def disk_info():
    """各磁盘分区占用率（只统计本地固定盘）。返回 [(盘符, 占用%, 已用GB, 总量GB)]。"""
    if not _WIN:
        return []
    out = []
    try:
        for part in psutil.disk_partitions():
            if "fixed" not in part.opts.lower():
                continue
            try:
                u = psutil.disk_usage(part.mountpoint)
                out.append((
                    part.device.rstrip("\\"),
                    int(round(u.percent)),
                    round(u.used / (1024 ** 3), 1),
                    round(u.total / (1024 ** 3), 1),
                ))
            except Exception:
                continue
    except Exception:
        pass
    return out


def process_count():
    """当前运行的进程总数。"""
    if not _WIN:
        return None
    try:
        return len(psutil.pids())
    except Exception:
        return None


def _snapshot_cpu_percent(interval):
    """两次原生快照算出每个进程的 CPU%（相对单逻辑核，可超 100%）。

    返回 {pid: (name, cpu_percent)}；原生快照不可用/失败返回 None，由调用方回退 psutil。
    排除规则与 psutil 路径保持一致：系统空闲进程、名字为空的条目不计入。
    """
    try:
        from . import proc_snapshot

        first = proc_snapshot.snapshot()
        if not first:
            return None
        time.sleep(interval)
        second = proc_snapshot.snapshot()
        if not second:
            return None
    except Exception:
        # 原生快照任何意外（导入失败/API 异常）都回退 psutil，绝不让体检丢项。
        return None
    out = {}
    for pid, now in second.items():
        before = first.get(pid)
        if not before:
            continue  # 采样窗口内新建的进程：没有基线，不猜
        name = now.get("name") or ""
        if not name or name.lower() in ("system idle process", "idle"):
            continue
        delta = (now["user"] + now["kernel"]) - (before["user"] + before["kernel"])
        if delta <= 0:
            continue
        out[pid] = (name, delta / 1e7 / interval * 100.0)
    return out


def top_processes(n=5, interval=0.3):
    """CPU 占用最高的 n 个进程，返回 [(名字, CPU%)]。
    用短窗口采样，避免体检时卡顿太久。

    v1.0.18：优先走原生全量快照（一次系统调用，388 进程实测 0.0059s），
    不可用时回退原 psutil 逐进程采样（2.69ms/个）。两条路返回格式与语义一致。
    """
    if not _WIN:
        return []
    try:
        fast = _snapshot_cpu_percent(interval)
        if fast is not None:
            scored = [(name, round(cpu, 1)) for name, cpu in fast.values() if cpu > 0]
            scored.sort(key=lambda x: x[1], reverse=True)
            return scored[:n]
        procs = list(psutil.process_iter(["pid", "name"]))
        for p in procs:
            try:
                p.cpu_percent(interval=None)  # 建立采样基线
            except Exception:
                pass
        time.sleep(interval)
        scored = []
        for p in procs:
            try:
                name = p.info["name"] or ""
                # 排除系统空闲进程和自身——它们不代表真实负载
                if name.lower() in ("system idle process", "idle"):
                    continue
                cpu = p.cpu_percent(interval=None)
                if cpu and cpu > 0:
                    scored.append((name, round(cpu, 1)))
            except Exception:
                continue
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:n]
    except Exception:
        return []


def top_processes_with_pid(n=8, interval=0.3, name_filter=None):
    """CPU 占用最高的 n 个进程，带 PID，供结束进程前精确定位。

    返回 [{"name", "pid", "cpu_percent"}]。与 top_processes 共用采样窗口，
    但保留 PID——没有真实 PID 就绝不允许结束进程。

    name_filter：进程名子串（大小写不敏感）。给定时不按 CPU 排序，
    返回该名称匹配的全部进程（同样带真实 PID），供结束低占用进程前定位——
    空闲进程 CPU≈0，永远进不了 CPU 前 N 列表。
    """
    if not _WIN:
        return []
    try:
        if name_filter:
            needle = name_filter.strip().lower()
            if not needle:
                name_filter = None
        procs = list(psutil.process_iter(["pid", "name"]))
        if name_filter:
            matched = []
            for p in procs:
                try:
                    name = p.info["name"] or ""
                    if needle in name.lower():
                        matched.append({
                            "name": name,
                            "pid": int(p.info["pid"]),
                            "cpu_percent": None,
                        })
                except Exception:
                    continue
            return matched[:n]
        # v1.0.18：优先走原生全量快照，不可用时回退 psutil 逐进程采样。
        fast = _snapshot_cpu_percent(interval)
        if fast is not None:
            scored = [
                {"name": name, "pid": int(pid), "cpu_percent": round(cpu, 1)}
                for pid, (name, cpu) in fast.items() if cpu > 0
            ]
            scored.sort(key=lambda x: x["cpu_percent"], reverse=True)
            return scored[:n]
        for p in procs:
            try:
                p.cpu_percent(interval=None)  # 建立采样基线
            except Exception:
                pass
        time.sleep(interval)
        scored = []
        for p in procs:
            try:
                name = p.info["name"] or ""
                if name.lower() in ("system idle process", "idle"):
                    continue
                cpu = p.cpu_percent(interval=None)
                if cpu and cpu > 0:
                    scored.append({
                        "name": name,
                        "pid": int(p.info["pid"]),
                        "cpu_percent": round(cpu, 1),
                    })
            except Exception:
                continue
        scored.sort(key=lambda x: x["cpu_percent"], reverse=True)
        return scored[:n]
    except Exception:
        return []


def startup_count():
    """Count common Run/RunOnce values and Startup-folder items without reading commands."""
    if not _WIN:
        return None
    try:
        import winreg
        count = 0
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for sub in (
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                r"Software\Microsoft\Windows\CurrentVersion\RunOnce",
            ):
                try:
                    with winreg.OpenKey(root, sub) as k:
                        count += winreg.QueryInfoKey(k)[1]
                except Exception:
                    continue
        for folder in (
            os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup"),
            os.path.join(os.environ.get("PROGRAMDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup"),
        ):
            try:
                count += sum(1 for _ in os.scandir(folder))
            except OSError:
                continue
        return count
    except Exception:
        return None


def startup_entries(limit=100):
    """Read startup registrations without executing or changing them."""
    if not _WIN:
        return []
    import re
    import winreg

    entries = []

    def add(name, command, source):
        command = str(command or "").strip()
        match = re.match(r'^"([^"]+)"|^(\S+)', command)
        executable = (match.group(1) or match.group(2)) if match else ""
        executable = os.path.basename(os.path.expandvars(executable).strip('"'))
        entries.append({"name": str(name)[:160], "source": source, "executable": executable[:160]})

    for root, root_name in ((winreg.HKEY_CURRENT_USER, "当前用户"), (winreg.HKEY_LOCAL_MACHINE, "本机")):
        for subkey, kind in (
            (r"Software\Microsoft\Windows\CurrentVersion\Run", "Run"),
            (r"Software\Microsoft\Windows\CurrentVersion\RunOnce", "RunOnce"),
        ):
            try:
                with winreg.OpenKey(root, subkey, 0, winreg.KEY_READ) as key:
                    index = 0
                    while len(entries) < limit:
                        try:
                            name, command, _value_type = winreg.EnumValue(key, index)
                        except OSError:
                            break
                        index += 1
                        add(name, command, f"注册表·{root_name}·{kind}")
            except OSError:
                continue

    startup_dirs = (
        (os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup"), "启动文件夹·当前用户"),
        (os.path.join(os.environ.get("PROGRAMDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup"), "启动文件夹·所有用户"),
    )
    for folder, source in startup_dirs:
        if not folder or not os.path.isdir(folder):
            continue
        try:
            for name in os.listdir(folder):
                if len(entries) >= limit:
                    break
                entries.append({"name": name[:160], "source": source, "executable": "（快捷方式/文件）"})
        except OSError:
            continue
    return entries[:limit]


def internet_reachability(*, domain=_REACHABILITY_DOMAIN,
                          timeout=_REACHABILITY_TIMEOUT):
    """外网可达性：只读探测「域名能不能解析」，不改任何网络设置。

    v1.0.17：体检原来把这项恒标 ``not_tested``——问「网是不是断了」只能说
    「有活动网卡」。这里补一条轻量证据。

    **为什么只测 DNS 不 ping**：ping 走 ICMP，很多网络/防火墙直接封禁，
    通了也会报「不可达」= 假阴性。DNS 解析成功才是「本机到外网链路通」的
    硬证据；实测 DNS 78ms，ping 4 包要 3.1s（体检会从 2s 拖到 5s）。

    目标域名写死为模块常量，**不接受调用方传入任意 host**（防被当成内网
    扫描工具）。超时/失败一律降级为 ``available=False``，绝不把「测不到」
    说成「网络正常」，也不编造耗时。
    """
    if not domain:
        return {"available": False, "reason": "未配置探测域名"}
    try:
        import socket

        def work():
            started = time.monotonic()
            infos = socket.getaddrinfo(domain, None)
            elapsed = (time.monotonic() - started) * 1000.0
            return {
                "available": True,
                "domain": domain,
                "resolved": bool(infos),
                "elapsed_ms": round(elapsed, 1),
                "reachable": bool(infos),
            }

        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(work).result(timeout=max(0.2, float(timeout)))
    except Exception as exc:  # 超时/解析失败/无 socket 一律降级，绝不抛出去
        return {
            "available": False,
            "domain": domain,
            "reachable": False,
            "reason": "探测未完成：" + type(exc).__name__,
        }


def network_status():
    """Return active adapters, cumulative traffic and a short-window rate sample."""
    if not _WIN:
        return None
    try:
        before = psutil.net_io_counters(pernic=True) or {}
        sample_seconds = 0.5
        time.sleep(sample_seconds)
        after = psutil.net_io_counters(pernic=True) or {}
        sent = received = sent_delta = received_delta = 0
        active = []
        stats_by_name = psutil.net_if_stats()
        for name, addrs in psutil.net_if_addrs().items():
            stats = stats_by_name.get(name)
            if not stats or not stats.isup:
                continue
            has_routable_address = False
            for address in addrs:
                try:
                    parsed = ipaddress.ip_address(address.address.split("%")[0])
                except ValueError:
                    continue
                if not parsed.is_loopback and not parsed.is_link_local and not parsed.is_unspecified:
                    has_routable_address = True
                    break
            if not has_routable_address:
                continue
            active.append(name)
            old, new = before.get(name), after.get(name)
            if old is None or new is None:
                continue
            sent += new.bytes_sent
            received += new.bytes_recv
            sent_delta += max(0, new.bytes_sent - old.bytes_sent)
            received_delta += max(0, new.bytes_recv - old.bytes_recv)
        return {
            "active_nics": active[:5],
            "up_mb": round(sent / (1024 ** 2), 1),
            "down_mb": round(received / (1024 ** 2), 1),
            "upload_kb_per_s": round(sent_delta / sample_seconds / 1024, 1),
            "download_kb_per_s": round(received_delta / sample_seconds / 1024, 1),
            "sample_seconds": sample_seconds,
        }
    except Exception:
        return None


def recent_fault_events(hours=168, limit=15):
    """Read a small, privacy-minimized set of recent crash/power events."""
    if not _WIN:
        return {"events": [], "unavailable": True}
    try:
        import win32evtlog
    except ImportError:
        return {"events": [], "unavailable": True, "reason": "Windows Event Log API unavailable"}

    cutoff = time.time() - hours * 3600
    results = []
    logs_read = []
    logs_unavailable = []
    log_specs = {
        "Application": {1000, 1002},  # Application Error / Application Hang
        "System": {41, 6008, 1001},  # unexpected power loss / shutdown / bugcheck
    }
    flags = win32evtlog.EVENTLOG_BACKWARDS_READ | win32evtlog.EVENTLOG_SEQUENTIAL_READ
    for log_name, event_ids in log_specs.items():
        try:
            handle = win32evtlog.OpenEventLog(None, log_name)
        except Exception as exc:
            logs_unavailable.append({"log": log_name, "error_type": type(exc).__name__})
            continue
        logs_read.append(log_name)
        try:
            scanned = 0
            log_results = 0
            while scanned < 5000 and log_results < limit:
                records = win32evtlog.ReadEventLog(handle, flags, 0)
                if not records:
                    break
                stop_log = False
                for event in records:
                    scanned += 1
                    try:
                        event_time = event.TimeGenerated.timestamp()
                    except Exception:
                        continue
                    if event_time < cutoff:
                        stop_log = True
                        break
                    event_id = event.EventID & 0xFFFF
                    if event_id not in event_ids:
                        continue
                    item = {
                        "log": log_name,
                        "source": str(event.SourceName)[:100],
                        "event_id": event_id,
                        "time": event.TimeGenerated.strftime("%Y-%m-%d %H:%M:%S"),
                    }
                    inserts = list(event.StringInserts or [])
                    if log_name == "Application" and inserts:
                        item["application"] = os.path.basename(str(inserts[0]).strip())[:160]
                        if event_id == 1000 and len(inserts) > 6:
                            item["fault_module"] = os.path.basename(str(inserts[3]).strip())[:160]
                            item["exception_code"] = str(inserts[6])[:32]
                    results.append(item)
                    log_results += 1
                    if log_results >= limit:
                        break
                if stop_log:
                    break
        except Exception as exc:
            logs_unavailable.append({"log": log_name, "error_type": type(exc).__name__})
            continue
        finally:
            try:
                win32evtlog.CloseEventLog(handle)
            except Exception:
                pass
    results.sort(key=lambda item: item["time"], reverse=True)
    return {
        "lookback_hours": hours,
        "events": results[:limit],
        "logs_read": logs_read,
        "logs_unavailable": logs_unavailable,
        "note": "仅读取最近的应用崩溃/无响应与系统意外关机事件；不读取事件全文、用户路径或其他日志内容。",
    }


# Microsoft-Windows-Diagnostics-Performance/Operational 日志的事件 ID 100
# 记录每次开机的耗时拆解（BootTime=总耗时，MainPathBootTime=主启动路径，
# BootPostBootTime=启动后续工作）。本版本只做总耗时拆解，不查事件 101-110
# （拖慢开机的具体应用/驱动/服务，字段结构不同，留作后续扩展）；
# Windows 只在检测到性能降级时才记录事件 100，不是每次开机都有。
_BOOT_EVENT_LOG = "Microsoft-Windows-Diagnostics-Performance/Operational"
_BOOT_DURATION_EVENT_ID = 100
_BOOT_XML_NS = "{http://schemas.microsoft.com/win/2004/08/events/event}"


def _parse_boot_event_xml(xml_text):
    """从单条事件的渲染 XML 里取 EventData/Data 的 Name->Text 映射。

    解析失败（格式不符预期、字段缺失）一律返回空 dict，调用方按「这条事件
    没有可用数据」处理，不编造字段值。
    """
    import xml.etree.ElementTree as ET

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return {}, None
    time_created = None
    system_el = root.find(f"{_BOOT_XML_NS}System")
    if system_el is not None:
        time_el = system_el.find(f"{_BOOT_XML_NS}TimeCreated")
        if time_el is not None:
            time_created = time_el.get("SystemTime")
    fields = {}
    event_data = root.find(f"{_BOOT_XML_NS}EventData")
    if event_data is not None:
        for data_el in event_data.findall(f"{_BOOT_XML_NS}Data"):
            name = data_el.get("Name")
            if name:
                fields[name] = (data_el.text or "").strip()
    return fields, time_created


def _ms_to_seconds(value):
    try:
        ms = float(value)
    except (TypeError, ValueError):
        return None
    if ms < 0:
        return None
    return round(ms / 1000.0, 1)


def boot_time_report(limit=5):
    """读最近几次开机的耗时拆解（只读，不执行任何修复）。

    数据来源是 Windows 自带的 Diagnostics-Performance 诊断日志，不是本模块
    主动测量——这个日志通道只在系统认为性能有降级时才写事件 100，不是每次
    开机都有记录；查不到不代表开机很快，必须如实说明，不能当成"正常"汇报。
    """
    if not _WIN:
        return {"records": [], "unavailable": True}
    try:
        import win32evtlog
    except ImportError:
        return {"records": [], "unavailable": True, "reason": "Windows Event Log API unavailable"}

    try:
        query = win32evtlog.EvtQuery(
            _BOOT_EVENT_LOG, win32evtlog.EvtQueryChannelPath | win32evtlog.EvtQueryReverseDirection,
            f"*[System[EventID={_BOOT_DURATION_EVENT_ID}]]", None,
        )
    except Exception as exc:
        return {
            "records": [], "unavailable": True,
            "reason": f"{type(exc).__name__}: 打不开开机耗时诊断日志（可能被禁用或清空）",
        }

    records = []
    try:
        while len(records) < max(1, min(int(limit), 20)):
            try:
                events = win32evtlog.EvtNext(query, 1)
            except Exception:
                break
            if not events:
                break
            try:
                xml_text = win32evtlog.EvtRender(events[0], win32evtlog.EvtRenderEventXml)
            except Exception:
                continue
            fields, time_created = _parse_boot_event_xml(xml_text)
            if not fields:
                continue
            records.append({
                "time": time_created,
                "boot_seconds": _ms_to_seconds(fields.get("BootTime")),
                "main_path_seconds": _ms_to_seconds(fields.get("MainPathBootTime")),
                "post_boot_seconds": _ms_to_seconds(fields.get("BootPostBootTime")),
            })
    except Exception as exc:
        return {
            "records": records, "unavailable": not records,
            "reason": f"{type(exc).__name__}: 读取过程中意外中断，以下为已读到的部分",
        }
    finally:
        try:
            win32evtlog.EvtClose(query)
        except Exception:
            pass

    return {
        "records": records,
        "unavailable": False,
        "note": (
            "数据来自 Windows 自带的开机耗时诊断日志，只在系统认为性能降级时才记录，"
            "不是每次开机都有；没有记录不代表开机很快，只代表这段时间没有被系统标记为慢。"
        ),
    }


# Win32_PnPEntity.ConfigManagerErrorCode：0 = 设备正常；非 0 = 设备管理器会显示
# 感叹号/红叉/问号一类的问题标记。非零码本身只说明"有问题"，不说明根因
# （驱动缺失/冲突/硬件故障都可能导致同一个码），不做错误码含义翻译，原样带回。
_DRIVER_PROBLEM_LIMIT = 30


def device_driver_status(limit=_DRIVER_PROBLEM_LIMIT):
    """查设备管理器里标记为有问题的设备（只读，不安装/卸载/更新任何驱动）。"""
    if not _WIN:
        return {"devices": [], "unavailable": True}
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return {"devices": [], "unavailable": True, "reason": "WMI/COM API unavailable"}

    com_ready = False
    try:
        pythoncom.CoInitialize()
        com_ready = True
        wmi = win32com.client.GetObject("winmgmts:")
        entities = wmi.ExecQuery(
            "SELECT Name, DeviceID, ConfigManagerErrorCode FROM Win32_PnPEntity "
            "WHERE ConfigManagerErrorCode != 0"
        )
        devices = []
        for entity in entities:
            if len(devices) >= max(1, min(int(limit), 100)):
                break
            try:
                code = int(entity.ConfigManagerErrorCode)
            except (TypeError, ValueError):
                continue
            if code == 0:
                continue
            devices.append({
                "name": str(entity.Name or "未知设备")[:160],
                "device_id": str(entity.DeviceID or "")[:160],
                "config_manager_error_code": code,
            })
        return {
            "devices": devices,
            "unavailable": False,
            "note": (
                "ConfigManagerErrorCode 非 0 表示设备管理器标记了问题，"
                "但同一个错误码可能对应驱动缺失、驱动冲突或硬件故障等不同根因，"
                "这里不翻译码的具体含义，需要结合设备名称和用户描述进一步判断。"
            ),
        }
    except Exception as exc:
        return {
            "devices": [], "unavailable": True,
            "reason": f"{type(exc).__name__}: WMI 查询失败",
        }
    finally:
        if com_ready:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


# ---- 电源计划只读报告（阶段2第六包）-------------------------------------
#
# 只做三条只读 powercfg 命令（getactivescheme / list / query），不改任何
# 电源设置。切换计划是另一个「提权动作」（maintenance.set_power_plan），
# 两者职责分开：这里只让模型/用户看清当前状态，不提供任何改变入口。
# 命令写死、shell=False，不接受调用方指定参数，不存在被当成任意命令执行的路径。
_POWER_GUID_RE = re.compile(
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)


def _parse_powercfg_active(text):
    """从 powercfg /getactivescheme 输出里解析当前计划 GUID + 名字。

    中英文输出都形如 ``... GUID  (计划名)``；名字可能因系统语言而异，
    原样带回，不翻译成中文，也不猜型号。
    """
    if not isinstance(text, str) or not text.strip():
        return None
    guid_match = _POWER_GUID_RE.search(text)
    if not guid_match:
        return None
    tail = text[guid_match.end():]
    name_match = re.search(r"\(([^)]{1,80})\)", tail)
    return {
        "guid": guid_match.group(1).lower(),
        "name": name_match.group(1).strip() if name_match else "",
    }


def _parse_powercfg_list(text):
    """解析 powercfg /list：返回 [{name, guid, active}, ...]，失败返回 None。

    真实格式（中英文一致，v0.63.0 真机核过）是
    ``电源方案 GUID: <GUID>  (计划名) *`` —— GUID 在前、名字在圆括号里，
    活动标记 ``*`` 在行尾。别按「名字 (GUID)」去解析，那会把每一行都漏掉。
    """
    if not isinstance(text, str) or not text.strip():
        return None
    plans = []
    for line in text.splitlines():
        guid_match = _POWER_GUID_RE.search(line)
        if not guid_match:
            continue
        guid = guid_match.group(1).lower()
        tail = line[guid_match.end():]
        name_match = re.search(r"\(([^)]{1,80})\)", tail)
        name = name_match.group(1).strip() if name_match else ""
        active = "*" in tail
        plans.append({"name": name, "guid": guid, "active": active})
    return plans or None


def _parse_powercfg_sleep_timeout(text):
    """解析 powercfg /query SCHEME_CURRENT SUB_SLEEP 的睡眠超时（分钟）。

    Windows 中文版写「当前交流电源设置索引: 0x...」，英文版写
    "Current AC Power Setting Index: 0x..."。十六进制值是分钟数；
    0 表示「从不」。两边都取不到就返回 None，绝不当成某个具体值汇报。
    """
    if not isinstance(text, str) or not text.strip():
        return None

    def _pick(ac_patterns, dc_patterns):
        def _find(patterns):
            for pattern in patterns:
                match = re.search(pattern, text, re.IGNORECASE)
                if match:
                    try:
                        return int(match.group(1), 16)
                    except (TypeError, ValueError):
                        return None
            return None
        return _find(ac_patterns), _find(dc_patterns)

    ac, dc = _pick(
        [r"当前交流电源设置索引\s*:\s*0x([0-9a-f]+)", r"Current AC Power Setting Index\s*:\s*0x([0-9a-f]+)"],
        [r"当前直流电源设置索引\s*:\s*0x([0-9a-f]+)", r"Current DC Power Setting Index\s*:\s*0x([0-9a-f]+)"],
    )
    if ac is None and dc is None:
        return None
    return {
        "ac_minutes": ac,
        "dc_minutes": dc,
        "note": "0 表示「从不自动睡眠」；值为十六进制分钟数，已转成十进制。",
    }


def power_plan_report(runner=None):
    """只读读取当前电源计划、全部可用计划与睡眠超时（阶段2第六包）。

    三条命令都是只读的普通权限命令，不需要管理员授权。每项独立降级：
    某项读不到只标 unavailable，不影响其它项，也绝不把「查不到」说成
    「没有计划」或「设置正常」。``runner`` 可注入，便于单测与变异测试。
    """
    if not _WIN:
        return {"active": None, "plans": None, "sleep_timeout": None, "unavailable": True}
    import subprocess

    def _default_run(argv):
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            argv, capture_output=True, text=True, encoding="mbcs", errors="replace",
            timeout=20, shell=False, creationflags=flags,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"退出码 {proc.returncode}")
        return (proc.stdout or "") + (proc.stderr or "")

    run = runner or _default_run
    result = {"active": None, "plans": None, "sleep_timeout": None, "unavailable": False, "errors": []}
    commands = (
        ("active", ("powercfg", "/getactivescheme"), _parse_powercfg_active),
        ("plans", ("powercfg", "/list"), _parse_powercfg_list),
        ("sleep_timeout", ("powercfg", "/query", "SCHEME_CURRENT", "SUB_SLEEP"), _parse_powercfg_sleep_timeout),
    )
    for key, argv, parser in commands:
        try:
            result[key] = parser(run(argv))
        except Exception as exc:
            result["errors"].append(f"{key}: {type(exc).__name__}: {exc}")
    result["unavailable"] = all(result[k] is None for k, _, _ in commands)
    return result


# ---- 服务状态只读查询（阶段2第七包）-------------------------------------
#
# 只查状态、不启动/停止/改任何服务。用 WMI Win32_Service 而不是 sc.exe：
# sc.exe 在部分受管环境/沙箱里被列进程序黑名单拦普通命令执行（实测 WinError 5），
# WMI 只读查询通道同样能拿到真实状态且更可控。真正的服务重启是另一个提权动作
# （maintenance.restart_service），两者职责分开，这里不提供任何改变入口。
_SERVICE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _valid_service_name(value):
    return bool(isinstance(value, str) and _SERVICE_NAME_RE.match(value))


def service_status(name):
    """只读查一个 Windows 服务的状态（阶段2第七包）。

    服务名走字符白名单 + WMI 查询里的单引号转义，不接受任意字符串拼进 WQL。
    查不到服务或查询失败如实标 available=False，绝不说成「服务正常」。
    """
    if not _valid_service_name(name):
        return {"service": name, "available": False, "reason": "服务名格式无效"}
    if not _WIN:
        return {"service": name, "available": False, "reason": "非 Windows 环境"}
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return {"service": name, "available": False, "reason": "WMI/COM API unavailable"}

    com_ready = False
    try:
        pythoncom.CoInitialize()
        com_ready = True
        wmi = win32com.client.GetObject("winmgmts:")
        # 服务名已经过 _SERVICE_NAME_RE 字符白名单（不含引号），这里再显式转义
        # 单引号做防御纵深，杜绝任何 WQL 注入可能。
        safe = name.replace("'", "''")
        query = (
            "SELECT Name, DisplayName, State, StartMode FROM Win32_Service "
            f"WHERE Name='{safe}'"
        )
        entities = list(wmi.ExecQuery(query))
        if not entities:
            return {"service": name, "available": False, "reason": "找不到这个服务"}
        entity = entities[0]
        return {
            "service": name,
            "name": str(entity.Name or name),
            "display_name": str(entity.DisplayName or "")[:120],
            "state": str(entity.State or "")[:40],
            "start_mode": str(entity.StartMode or "")[:40],
            "available": True,
        }
    except Exception as exc:
        return {
            "service": name, "available": False,
            "reason": f"{type(exc).__name__}: WMI 查询失败",
        }
    finally:
        if com_ready:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


# ---- 蓝屏/转储只读报告（阶段2第八包）-------------------------------------
#
# 纯只读诊断：列转储文件清单 + 读 System 日志里的 BugCheck(1001)/意外关机(6008)
# 事件精简摘要。不解析 .dmp 二进制内容（那是 WinDbg + 符号表的专业活），
# 不翻译 bugcheck 码含义、不猜根因，原样带回、诚实降级。
_BUGCHECK_EVENT_IDS = {1001, 6008}


def _parse_blue_screen_event_xml(xml_text):
    """从一条事件 XML 里解析蓝屏摘要，失败返回 None。

    只取：event_id / 时间 / bugcheck 码 + 参数（EventData 里的十六进制，
    原样带回）。不取 Computer 名、用户路径等隐私字段。
    """

    if not isinstance(xml_text, str) or not xml_text.strip():
        return None

    def _tag(name):
        m = re.search(rf"<{name}[^>]*>([^<]{{1,80}})</{name}>", xml_text)
        return m.group(1).strip() if m else None

    def _attr_time():
        m = re.search(r"<TimeCreated[^>]*SystemTime='([^']+)'", xml_text)
        return m.group(1) if m else None

    eid = _tag("EventID")
    try:
        event_id = int(eid)
    except (TypeError, ValueError):
        return None
    item = {"event_id": event_id, "time": _attr_time()}
    if event_id == 1001:
        # BugCheck 事件把 bugcheck 码和四个参数放在 EventData 的 Data 元素里，
        # 名称通常是 BugCheckCode / BugCheckParameter1..4，值是十六进制文本。
        data = {}
        for name, value in re.findall(
            r"<Data[^>]*Name='([^']+)'[^>]*>([^<]{1,64})</Data>", xml_text
        ):
            data[name] = value.strip()
        code = data.get("BugCheckCode") or _tag("BugCheckCode")
        item["bugcheck_code"] = code or None
        params = [
            data.get(f"BugCheckParameter{i}") or data.get(f"Param{i}")
            for i in range(1, 5)
        ]
        item["bugcheck_parameters"] = [p for p in params if p] or None
    return item


def _collect_dump_files(minidump_dir=None, memory_path=None, lister=None, stater=None):
    """列转储文件元数据（只列 name/size/修改时间，绝不读内容）。

    ``lister``/``stater`` 可注入便于测试；真实调用用 glob + os.stat。
    """
    import glob as _glob

    minidump_dir = minidump_dir or os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"), "Minidump"
    )
    memory_path = memory_path or os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"), "MEMORY.DMP"
    )
    do_list = lister or (lambda pat: _glob.glob(pat))
    do_stat = stater or os.stat
    dumps = []
    errors = []
    try:
        for path in sorted(do_list(os.path.join(minidump_dir, "*.dmp"))):
            try:
                info = do_stat(path)
                dumps.append({
                    "name": os.path.basename(path),
                    "size_bytes": int(info.st_size),
                    "modified": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(info.st_mtime)),
                })
            except Exception as exc:
                errors.append(f"minidump stat: {type(exc).__name__}")
    except Exception as exc:
        errors.append(f"minidump list: {type(exc).__name__}")
    try:
        info = do_stat(memory_path)
        dumps.append({
            "name": os.path.basename(memory_path),
            "size_bytes": int(info.st_size),
            "modified": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(info.st_mtime)),
        })
    except Exception:
        pass  # MEMORY.DMP 不存在是常态，不算错误
    return dumps, errors


def blue_screen_report(hours=720, limit=15, dump_scanner=None, event_reader=None):
    """只读蓝屏/转储报告（阶段2第八包）。

    ``dump_scanner``/``event_reader`` 可注入便于测试。两项各自降级，
    转储目录或事件日志读不到只标 unavailable，绝不说成「没有蓝屏」。
    """
    result = {
        "dump_files": [], "dump_available": False,
        "events": [], "events_available": False,
        "unavailable": True, "errors": [],
    }
    if not _WIN and dump_scanner is None and event_reader is None:
        result["errors"].append("非 Windows 环境")
        return result

    # 1) 转储文件清单
    try:
        if dump_scanner is not None:
            dumps, errors = dump_scanner()
        else:
            dumps, errors = _collect_dump_files()
        result["dump_files"] = dumps
        result["dump_available"] = True
        result["errors"].extend(errors)
    except Exception as exc:
        result["errors"].append(f"dump: {type(exc).__name__}: {exc}")

    # 2) 蓝屏事件
    try:
        if event_reader is not None:
            events = event_reader(hours, limit)
        else:
            events = _read_blue_screen_events(hours, limit)
        result["events"] = events
        result["events_available"] = True
    except Exception as exc:
        result["errors"].append(f"events: {type(exc).__name__}: {exc}")

    result["unavailable"] = not (result["dump_available"] or result["events_available"])
    result["note"] = (
        "只列转储文件元数据、不解析 .dmp 内容（需要 WinDbg 等专业工具 + 符号表）；"
        "bugcheck 码/参数原样带回、不翻译含义、不猜根因。查不到事件不代表没蓝过屏"
        "（日志可能被清理或轮转）。"
    )
    return result


def _read_blue_screen_events(hours=720, limit=15):
    """从 System 日志读 1001/6008 事件精简摘要（只读）。"""
    import win32evtlog

    cutoff = time.time() - max(1, min(int(hours), 24 * 30)) * 3600
    flag = win32evtlog.EvtQueryChannelPath | win32evtlog.EvtQueryReverseDirection
    query = win32evtlog.EvtQuery(
        "System", flag,
        "*[System[(EventID=1001 or EventID=6008)]]", None,
    )
    events = []
    scanned = 0
    try:
        while len(events) < max(1, min(int(limit), 50)) and scanned < 5000:
            batch = win32evtlog.EvtNext(query, 1)
            if not batch:
                break
            scanned += 1
            try:
                xml = win32evtlog.EvtRender(batch[0], win32evtlog.EvtRenderEventXml)
            except Exception:
                continue
            item = _parse_blue_screen_event_xml(xml)
            if not item:
                continue
            # 按 SystemTime 粗筛时间窗（ISO UTC），解析不了就保留，交由上层判断。
            stamp = item.get("time")
            if stamp:
                try:
                    epoch = datetime.datetime.fromisoformat(
                        stamp.replace("Z", "+00:00")
                    ).timestamp()
                    if epoch < cutoff:
                        break
                except Exception:
                    pass
            events.append(item)
    finally:
        try:
            query.close()  # PyHANDLE.close() 才是正确关法（EvtClose 不存在）
        except Exception:
            pass
    return events


# ---- hosts 文件只读查看（阶段2第十包）------------------------------------
#
# 只读读取系统 hosts 的文本 + 精简条目，**不修改**。编辑走另一个提权动作
# （maintenance.edit_hosts），两者职责分开：这里只让模型/用户看清现状，
# 编辑前必须先调这个工具拿指纹，防止盲写覆盖已有映射。
_HOSTS_PATH = os.path.join(
    os.environ.get("SystemRoot", r"C:\Windows"), "System32", "drivers", "etc", "hosts"
)
# IPv4 严格校验（每段 0-255，拒绝 999.999.999.999 这类越界写法——read 报告和
# write 校验都要一致，写 hosts 是系统文件，宁可拒不可放）。
_IPV4_RE = re.compile(
    r"^(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?:\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}$"
)
_HOSTS_IP_RE = _IPV4_RE
_HOSTS_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,253}$")


def _parse_hosts_text(text):
    """把 hosts 文本解析成精简条目，失败返回 None。

    只保留 IP + 主机名，注释/空行忽略；不返回整行原文里的用户自定义备注，
    避免把隐私内容带进对话。IP 用点分十进制粗校验，不做真实网段语义判断。
    """
    if not isinstance(text, str):
        return None
    entries = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split()
        ip = parts[0] if parts else ""
        hosts = [p for p in parts[1:] if not p.startswith("#")]
        if not _HOSTS_IP_RE.match(ip) or not hosts:
            continue
        valid_hosts = [h for h in hosts if _HOSTS_HOST_RE.match(h)]
        if valid_hosts:
            entries.append({"ip": ip, "hosts": valid_hosts[:20]})
    return entries


def hosts_report(path=None):
    """只读查看 hosts 文件：原文 + 精简条目 + 元数据 + 指纹（阶段2第十包）。

    ``path`` 仅供测试注入；生产恒用固定的系统路径。读不到如实降级，
    绝不说成「hosts 是空的/没问题」。
    """
    target = path or _HOSTS_PATH
    result = {
        "path": target, "content": None, "entries": None,
        "size_bytes": None, "modified": None, "fingerprint": None,
        "available": False,
    }
    try:
        info = os.stat(target)
        result["size_bytes"] = int(info.st_size)
        result["modified"] = time.strftime(
            "%Y-%m-%d %H:%M:%S", time.localtime(info.st_mtime)
        )
    except Exception as exc:
        result["reason"] = f"{type(exc).__name__}: 读不到 hosts 文件元数据"
        return result
    try:
        with open(target, "r", encoding="utf-8-sig", errors="replace", newline="") as source:
            text = source.read()
    except Exception as exc:
        result["reason"] = f"{type(exc).__name__}: 读不出 hosts 文件内容"
        return result
    result["content"] = text
    result["entries"] = _parse_hosts_text(text)
    result["fingerprint"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    result["available"] = True
    return result


def card_snapshot(interval=0.5, with_top=False):
    """一次采齐卡片面板常显数据，返回 dict。

    关键：CPU 采样只做一次，所有卡片共用，避免多卡片重复采样卡顿。
    with_top=True 才跑全量进程采样（慢，只在"系统体检"卡片点击时用）。
    """
    cpu, cores = cpu_detail(interval)
    mem = memory_usage()
    data = {
        "cpu": cpu,
        "cores": cores,
        "mem": mem,
        "disks": disk_info(),
        "processes": process_count(),
        "startup": startup_count(),
        "network": network_status(),
        "uptime": uptime(),
    }
    if with_top:
        data["top"] = top_processes(5, interval=0.25)
    return data


def snapshot(cpu_interval=0.5):
    """生成一段精准、可拼进对话上下文的环境快照文本。

    cpu_interval 可调小以降低常驻轮询的耗电；默认 0.5 秒适合按需调用。
    """
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    title, proc_name = foreground_info()
    cpu, cores = cpu_detail(cpu_interval)
    mem = memory_usage()
    up = uptime()

    lines = [
        f"当前时间：{now}",
        f"操作系统：{platform.system()} {platform.release()}",
    ]
    # 前台窗口：进程名 + 标题，让 AI 明确知道用户在用什么
    if proc_name and title:
        lines.append(f"用户当前程序：{proc_name}（窗口：{title}）")
    elif proc_name:
        lines.append(f"用户当前程序：{proc_name}")
    elif title:
        lines.append(f"用户当前窗口：{title}")

    # CPU：真实采样值 + 核心数
    if cpu is not None:
        core_txt = f"，{cores} 逻辑核" if cores else ""
        lines.append(f"CPU 占用：{cpu}%{core_txt}")

    # 内存：占用率 + 已用/总量
    if mem:
        lines.append(
            f"内存占用：{mem['percent']}%（已用 {mem['used_gb']} / {mem['total_gb']} GB）"
        )

    # 开机时长
    if up:
        lines.append(f"开机已运行：{up}")

    # v0.56.1：文件白名单的真实目录（2026-11-28 实录：文档在 D 盘、桌面在 C 盘，
    # 模型照文档路径拼出 D:\\...\\Desktop，复制连错两次）。直接给出真实路径。
    lines.extend(_folder_lines())

    return "\n".join(lines)


def _folder_lines():
    """文件操作白名单目录的真实路径（取自 file_ops，与安全检查同一来源）；失败静默降级。"""
    try:
        from . import file_ops
        desktop, documents, downloads, output = file_ops.whitelist_roots()
    except Exception:
        return []
    return [
        f"真实目录（文件操作必须原样使用，不要自己拼用户名或盘符）：桌面={desktop}；"
        f"文档={documents}；下载={downloads}；小伴输出={output}",
    ]
