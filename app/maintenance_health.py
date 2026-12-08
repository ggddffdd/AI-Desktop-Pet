"""只读电脑维护体检与维护动作的定向验收指引。

体检把分散的系统采样整理成「证据 + 启发式建议 + 下一步只读工具」，
不执行修复、不武装临时文件清理清单，也不代替用户的确认。
验收指引只告诉大脑下一步该读什么，不在代码里自动回读或重放。

v1.0.17 起补齐三项原来恒标「没查」的 coverage（文件索引现状 / 联网可达性 /
回收站体积），全部仍只读：索引只读库计数不触发扫描，可达性只测域名解析
不 ping（ICMP 常被封禁），回收站只统计体积不清空。
"""
from __future__ import annotations

import datetime
from typing import Any, Callable, Dict, Iterable, Optional

from . import environment


MAINTENANCE_ACTIONS = frozenset({
    "clean_temp_files", "end_process", "toggle_startup", "rebuild_index",
    "network_repair", "sfc_scan", "firewall_rule_lookup", "open_settings",
    "set_power_plan",  # v0.63.0：切换电源计划（提权、高风险）
    "restart_service",  # v0.64.0：重启白名单服务（提权、高风险）
    "dism_scan",  # v0.66.0：DISM 组件存储只读扫描（提权、高风险）
    "edit_hosts",  # v0.67.0：编辑 hosts 文件（提权、高风险、可撤销）
    "empty_recycle_bin",  # v0.69.0：清空回收站（提权、高风险、不可撤销）
})


def _finite_number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _collect(name: str, collector: Callable[[], Any], errors: list[str]) -> Any:
    """单项采集失败只降级该项，绝不把异常文本或堆栈带回工具结果。"""
    try:
        value = collector()
    except Exception:
        errors.append(name)
        return None
    if value is None:
        errors.append(name)
    return value


def _normalize_disks(raw: Any) -> list[Dict[str, Any]]:
    disks = []
    for item in raw or []:
        if not isinstance(item, (list, tuple)) or len(item) != 4:
            continue
        drive, used_percent, used_gb, total_gb = item
        percent = _finite_number(used_percent)
        used = _finite_number(used_gb)
        total = _finite_number(total_gb)
        if percent is None or used is None or total is None:
            continue
        disks.append({
            "drive": str(drive),
            "used_percent": int(round(percent)),
            "used_gb": used,
            "total_gb": total,
            "free_gb": round(max(0.0, total - used), 1),
        })
    return disks


def _normalize_network(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    active = raw.get("active_nics")
    if not isinstance(active, list):
        active = []
    return {
        "active_nics": [str(item)[:120] for item in active[:5]],
        "up_mb": _finite_number(raw.get("up_mb")),
        "down_mb": _finite_number(raw.get("down_mb")),
        "upload_kb_per_s": _finite_number(raw.get("upload_kb_per_s")),
        "download_kb_per_s": _finite_number(raw.get("download_kb_per_s")),
        "sample_seconds": _finite_number(raw.get("sample_seconds")),
    }


def _collect_file_index_status() -> Any:
    """只读取文件索引现状；**绝不触发建索引扫描**（那会全盘走目录）。

    体检是只读的：这里只开库读计数，不调 ``ensure_indexed`` / ``index_roots``。
    库打不开/不存在一律抛出去，由 ``_collect`` 统一降级成 errors。
    """
    from . import file_index as file_index_module

    index = file_index_module.FileIndex()
    try:
        return index.status()
    finally:
        try:
            index.close()
        except Exception:
            pass


def _normalize_file_index(raw: Any) -> Optional[Dict[str, Any]]:
    """文件索引现状：只留体检用得上的字段，不回数据库路径等实现细节。"""
    if not isinstance(raw, dict):
        return None
    indexed = raw.get("indexed_count")
    if isinstance(indexed, bool) or not isinstance(indexed, int):
        return None
    return {
        "indexed_count": indexed,
        "last_scan": _finite_number(raw.get("last_scan")),
        "roots_count": len(raw.get("roots") or []) if isinstance(raw.get("roots"), list) else 0,
        "fts5": bool(raw.get("fts5")),
        "content_files": int(raw.get("content_files") or 0),
        "content_chunks": int(raw.get("content_chunks") or 0),
    }


def _normalize_reachability(raw: Any) -> Optional[Dict[str, Any]]:
    """联网可达性：只有真解析成功才算 reachable，测不到就如实标不可用。"""
    if not isinstance(raw, dict):
        return None
    available = bool(raw.get("available"))
    return {
        "available": available,
        "reachable": bool(raw.get("reachable")) if available else False,
        "domain": str(raw.get("domain") or "")[:80],
        "elapsed_ms": _finite_number(raw.get("elapsed_ms")),
        "reason": str(raw.get("reason") or "")[:160],
    }


def _normalize_recycle_bin(raw: Any) -> Optional[Dict[str, Any]]:
    """回收站体积：只统计，不清空。数值是近似值，不等于可释放空间。"""
    if not isinstance(raw, dict):
        return None
    size_gb = _finite_number(raw.get("size_gb"))
    if size_gb is None:
        return None
    return {
        "size_gb": size_gb,
        "truncated": bool(raw.get("truncated")),
        "drive_count": len(raw.get("drives") or []) if isinstance(raw.get("drives"), list) else 0,
        "emptied": False,
    }


def _normalize_faults(raw: Any) -> Dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    events = raw.get("events") if isinstance(raw.get("events"), list) else []
    count = max(len(events), int(raw.get("count") or 0))
    at_least_limit = bool(raw.get("at_least_limit")) or count >= 15
    unavailable = raw.get("logs_unavailable") if isinstance(raw.get("logs_unavailable"), list) else []
    return {
        "lookback_hours": 24,
        "count": count,
        "at_least_limit": at_least_limit,
        "logs_unavailable": [
            {"log": str(item.get("log") or "unknown")[:40],
             "error_type": str(item.get("error_type") or "unknown")[:60]}
            for item in unavailable if isinstance(item, dict)
        ],
    }


def _normalize_top_processes(raw: Any) -> list[Dict[str, Any]]:
    result = []
    for item in raw or []:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            name, cpu = item[0], item[1]
        elif isinstance(item, dict):
            name, cpu = item.get("name"), item.get("cpu_percent")
        else:
            continue
        percent = _finite_number(cpu)
        if percent is None:
            continue
        result.append({"name": str(name or "unknown")[:120], "cpu_percent": percent})
    return result[:5]


def collect() -> tuple[Dict[str, Any], list[str]]:
    """采集体检信号；返回 (signals, unavailable_sections)。"""
    errors: list[str] = []
    cpu_raw = _collect("cpu", lambda: environment.cpu_detail(interval=0.3), errors)
    cpu = None
    if isinstance(cpu_raw, (list, tuple)) and len(cpu_raw) >= 2:
        percent = _finite_number(cpu_raw[0])
        cores = _finite_number(cpu_raw[1])
        if percent is not None:
            cpu = {
                "percent": int(round(percent)),
                "logical_cores": int(cores) if cores is not None else None,
                "sample_seconds": 0.3,
            }
    if cpu is None and "cpu" not in errors:
        errors.append("cpu")

    memory_raw = _collect("memory", environment.memory_usage, errors)
    memory = None
    if isinstance(memory_raw, dict):
        percent = _finite_number(memory_raw.get("percent"))
        if percent is not None:
            memory = {
                "percent": int(round(percent)),
                "used_gb": _finite_number(memory_raw.get("used_gb")),
                "total_gb": _finite_number(memory_raw.get("total_gb")),
            }
    if memory is None and "memory" not in errors:
        errors.append("memory")

    disks_raw = _collect("disks", environment.disk_info, errors)
    disks = _normalize_disks(disks_raw)

    # v1.0.14：仅当磁盘真的吃紧时才采占用归因（限时扫描，平时不白花时间）。
    attribution = None
    needs_attribution = any(
        isinstance(disk, dict)
        and ((_finite_number(disk.get("free_gb")) or 0) < 25
             or (_finite_number(disk.get("used_percent")) or 0) >= 90)
        for disk in disks
    )
    if needs_attribution:
        attribution = _collect("disk_attribution", environment.disk_usage_attribution, errors)
        if not isinstance(attribution, dict):
            attribution = None

    process_count = _collect("processes", environment.process_count, errors)
    top_raw = _collect("top_processes", lambda: environment.top_processes(5, interval=0.25), errors)
    processes = {
        "count": int(process_count) if isinstance(process_count, int) and not isinstance(process_count, bool) else None,
        "top_cpu": _normalize_top_processes(top_raw),
    }

    startup = _collect("startup", environment.startup_count, errors)
    network_raw = _collect("network", environment.network_status, errors)
    network = _normalize_network(network_raw)
    if network is None and "network" not in errors:
        errors.append("network")

    uptime = _collect("uptime", environment.uptime, errors)
    faults_raw = _collect(
        "recent_faults", lambda: environment.recent_fault_events(hours=24, limit=15), errors
    )

    # v1.0.17：补齐三项原来恒标「没查」的 coverage。全部只读、失败降级。
    # file_index 只读 status()（查库计数），**绝不触发建索引扫描**。
    file_index_raw = _collect("file_index", _collect_file_index_status, errors)
    file_index = _normalize_file_index(file_index_raw)

    # 联网可达性只测 DNS（不 ping：ICMP 常被封禁，通了也会误报不可达）。
    reach_raw = _collect("internet_reachability", environment.internet_reachability, errors)
    reachability = _normalize_reachability(reach_raw)

    # 回收站只统计体积，不清空、不删除、不武装清单。
    recycle_raw = _collect("recycle_bin", environment.recycle_bin_usage, errors)
    recycle_bin = _normalize_recycle_bin(recycle_raw)

    return {
        "cpu": cpu,
        "memory": memory,
        "disks": disks,
        "disk_attribution": attribution,
        "processes": processes,
        "startup_entry_count": int(startup) if isinstance(startup, int) and not isinstance(startup, bool) else None,
        "network": network,
        "recent_faults": _normalize_faults(faults_raw),
        "uptime": str(uptime) if uptime else None,
        "file_index": file_index,
        "internet_reachability": reachability,
        "recycle_bin": recycle_bin,
    }, sorted(set(errors))


def _finding(code: str, severity: str, title: str, evidence: str,
             next_step: str, next_tool: Optional[str] = None) -> Dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "title": title,
        "evidence": evidence,
        "next_step": next_step,
        "next_tool": next_tool,
        "auto_fix": False,
    }


def _has_attribution(signals: Dict[str, Any]) -> bool:
    """是否真的带回了占用归因（失败降级为 None 时不能谎称已扫）。"""
    attribution = signals.get("disk_attribution")
    return isinstance(attribution, dict) and bool(attribution.get("sections"))


def _coverage_file_index(signals: Dict[str, Any]) -> str:
    """文件索引 coverage：真读到库才算 inspected，读不到仍如实标未查。"""
    return "status_read" if isinstance(signals.get("file_index"), dict) else "not_inspected"


def _coverage_reachability(signals: Dict[str, Any]) -> str:
    """联网可达性 coverage：只有真完成探测才标 tested，测不到不等于已测。"""
    reach = signals.get("internet_reachability")
    if not isinstance(reach, dict):
        return "not_tested"
    return "tested" if reach.get("available") else "test_failed"


def _coverage_recycle_bin(signals: Dict[str, Any]) -> str:
    """回收站 coverage：独立统计到了就标 sized_only；归因顺带算过也算。"""
    if isinstance(signals.get("recycle_bin"), dict):
        return "sized_only"
    return "sized_only" if _has_attribution(signals) else "not_inspected"


def _attribution_text(attribution: Dict[str, Any]) -> str:
    """把归因压成一句人话；只说事实，不承诺可释放空间。"""
    parts: list[str] = []
    for section in attribution.get("sections") or []:
        if not isinstance(section, dict):
            continue
        top_dirs = [item for item in (section.get("top_dirs") or []) if isinstance(item, dict)]
        if not top_dirs:
            continue
        listed = "、".join(
            f"{item.get('name') or '?'} {item.get('size_gb')}GB" for item in top_dirs[:3]
        )
        parts.append(f"{section.get('drive') or '未知盘'} 占用靠前：{listed}")
    temp = attribution.get("user_temp")
    if isinstance(temp, dict) and temp.get("size_mb") is not None:
        parts.append(f"用户临时目录 {temp.get('size_mb')}MB")
    recycle = attribution.get("recycle_bin_gb")
    if recycle is not None:
        parts.append(f"回收站 {recycle}GB")
    if not parts:
        return ""
    return "占用归因（只读近似值，未删除）：" + "；".join(parts) + "。"


def evaluate(signals: Dict[str, Any], *, now: Optional[float] = None,
             unavailable: Iterable[str] = ()) -> Dict[str, Any]:
    """把体检信号变成确定性建议；阈值只是启发式，不是故障诊断。"""
    del now  # 保留时间参数，便于调用方做可复现评估。
    signals = dict(signals or {})
    if isinstance(signals.get("recent_faults"), dict):
        signals["recent_faults"] = _normalize_faults(signals.get("recent_faults"))
    missing = sorted(set(str(item) for item in unavailable if item))
    findings: list[Dict[str, Any]] = []

    cpu = signals.get("cpu") if isinstance(signals.get("cpu"), dict) else {}
    cpu_percent = _finite_number(cpu.get("percent"))
    if cpu_percent is not None and cpu_percent >= 90:
        findings.append(_finding(
            "cpu_high", "warning", "CPU 瞬时占用偏高",
            f"CPU 瞬时采样（0.3 秒窗口）为 {cpu_percent:.0f}%；单次偏高不等于持续故障。",
            "先读取高占用进程，结合用户当前操作判断；没有用户明确要求不要结束进程。",
            "get_top_processes",
        ))

    memory = signals.get("memory") if isinstance(signals.get("memory"), dict) else {}
    memory_percent = _finite_number(memory.get("percent"))
    if memory_percent is not None and memory_percent >= 90:
        findings.append(_finding(
            "memory_high", "warning", "内存占用偏高",
            f"物理内存占用率为 {memory_percent:.0f}%。",
            "读取高占用进程，先确认是否为用户正在使用的重要应用，再决定是否建议释放内存。",
            "get_top_processes",
        ))

    risky_disks = []
    for disk in signals.get("disks") or []:
        if not isinstance(disk, dict):
            continue
        free = _finite_number(disk.get("free_gb"))
        used = _finite_number(disk.get("used_percent"))
        if free is None or used is None:
            continue
        critical = free < 10 or used >= 95
        warning = free < 25 or used >= 90
        if critical or warning:
            risky_disks.append((disk, critical))
    if risky_disks:
        severity = "critical" if any(item[1] for item in risky_disks) else "warning"
        evidence = "；".join(
            f"{disk.get('drive') or '未知盘'} 已用 {disk.get('used_percent')}%，"
            f"剩余 {disk.get('free_gb')} GB"
            for disk, _critical in risky_disks
        )
        disk_finding = _finding(
            "disk_low", severity, "磁盘剩余空间偏低", evidence + "。",
            "先扫描当前用户临时目录并报告数量/容量；只有用户明确同意后才清理，且不把移入回收站当成已释放空间。",
            "scan_temp_cleanup",
        )
        attribution = signals.get("disk_attribution")
        if isinstance(attribution, dict) and attribution.get("sections"):
            disk_finding["attribution"] = attribution
            disk_finding["evidence"] = evidence + "。" + _attribution_text(attribution)
        findings.append(disk_finding)

    network = signals.get("network") if isinstance(signals.get("network"), dict) else {}
    active_nics = network.get("active_nics") if isinstance(network.get("active_nics"), list) else []
    if signals.get("network") is not None and not active_nics:
        findings.append(_finding(
            "network_down", "warning", "未检测到活动网卡",
            "系统网络采样没有返回已连接网卡；这不等于已经完成因特网可达性测试。",
            "先让用户确认网线或 Wi-Fi；用户明确要求修复时再选择刷新 DNS 或重新获取 IP。",
            "network_repair",
        ))

    startup = _finite_number(signals.get("startup_entry_count"))
    if startup is not None and startup >= 20:
        findings.append(_finding(
            "startup_many", "warning", "开机启动项较多",
            f"检测到 {startup:.0f} 个常见来源的开机启动项；数量多不直接等于异常。",
            "读取启动项清单，只建议用户复核明显不需要的项目，不要自动禁用。",
            "get_startup_entries",
        ))

    processes = signals.get("processes") if isinstance(signals.get("processes"), dict) else {}
    top_cpu = processes.get("top_cpu") if isinstance(processes.get("top_cpu"), list) else []
    if top_cpu and isinstance(top_cpu[0], dict):
        top = top_cpu[0]
        top_percent = _finite_number(top.get("cpu_percent"))
        if top_percent is not None and top_percent >= 80:
            findings.append(_finding(
                "process_cpu_high", "warning", "单个进程 CPU 采样较高",
                f"{str(top.get('name') or '未知进程')} 的短时 CPU 采样为 {top_percent:.1f}%；多核下进程百分比可超过 100%。",
                "先按名称读取真实 PID 并确认用户意图；没有用户明确要求不要结束进程。",
                "get_top_processes",
            ))

    faults = signals.get("recent_faults") if isinstance(signals.get("recent_faults"), dict) else {}
    fault_count = _finite_number(faults.get("count"))
    if fault_count is not None and fault_count >= 1:
        count_text = f"至少 {fault_count:.0f}" if faults.get("at_least_limit") or fault_count >= 15 else f"{fault_count:.0f}"
        findings.append(_finding(
            "recent_faults", "warning", "近 24 小时存在故障事件",
            f"精简事件查询返回 {count_text} 条崩溃、无响应或意外关机相关记录；未读取事件全文。",
            "读取精简故障事件，按应用名和时间向用户说明；不要凭事件存在就推断根因。",
            "get_recent_fault_events",
        ))

    severity_order = {"critical": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda item: severity_order.get(item["severity"], 9))
    core_available = any(signals.get(key) is not None for key in ("cpu", "memory")) or bool(signals.get("disks"))
    critical_count = sum(item["severity"] == "critical" for item in findings)
    if not core_available:
        overall = "unknown"
        summary = "核心系统指标采集不完整，无法判断当前整体状况。"
    elif critical_count:
        overall = "critical"
        summary = f"发现 {len(findings)} 项需优先关注的问题（含 {critical_count} 项严重）；本次只读，没有执行修复。"
    elif findings:
        overall = "attention"
        summary = f"发现 {len(findings)} 项建议关注的问题；本次只读，没有执行修复。"
    else:
        overall = "no_flagged_issues"
        summary = "本次采样未触发维护建议阈值；这不代表电脑没有所有问题。"

    return {
        "overall": overall,
        "summary": summary,
        "findings": findings,
        "signals": signals,
        "read_only": True,
        "auto_fix": False,
        "coverage": {
            "temp_cleanup": "sized_only" if _has_attribution(signals) else "not_scanned",
            "file_index": _coverage_file_index(signals),
            "internet_reachability": _coverage_reachability(signals),
            "recycle_bin": _coverage_recycle_bin(signals),
            "unavailable_sections": missing,
        },
        "note": "只读体检，未执行修复、未清空回收站、未修改任何网络设置；阈值是启发式建议，不是故障诊断。"
                "磁盘吃紧时附带的占用归因只统计体积近似值，不等于可释放空间，也没有生成清理清单。"
                "联网可达性只测域名解析（不 ping：ICMP 常被封禁，通了也会误报不可达）；"
                "文件索引只读库计数，不触发建索引扫描。",
    }


def checkup() -> Dict[str, Any]:
    """执行一次只读体检；ok 只表示报告生成成功，不表示电脑健康。"""
    signals, unavailable = collect()
    report = evaluate(signals, unavailable=unavailable)
    report.update({
        "ok": True,
        "tool": "maintenance_checkup",
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    })
    return report


def maintenance_acceptance_note(name: str, arguments: Any, status: str) -> str:
    """返回动作后的定向复测指引；代码不自动执行这里的任何工具。"""
    if name not in MAINTENANCE_ACTIONS:
        return ""
    arguments = arguments if isinstance(arguments, dict) else {}
    if status == "completed":
        prefix = "动作已执行且自动验证通过，仍按下面范围如实汇报。"
    else:
        prefix = "动作可能已执行，但结果未验证或验证未通过；不要声称修复成功，也不要自动重放。"

    if name == "clean_temp_files":
        detail = (
            "用 scan_temp_cleanup 复扫并报告最新候选数量/容量；复扫出现的新文件不等于原清单清理失败。"
            "文件移入回收站不等于磁盘空间立即增加，只有清空回收站后才真正释放空间。"
        )
    elif name == "end_process":
        process_name = str(arguments.get("name") or "").strip()
        detail = (
            f"用 get_top_processes 传 name={process_name} 回读真实进程与 PID，确认原进程是否仍存在；"
            "若同名新进程出现，可能是 PID 被复用，不要误判为原进程未退出。"
        )
    elif name == "toggle_startup":
        detail = (
            "用 get_startup_entries 回读，确认目标启动项是否已从清单消失；"
            "需要恢复时只能走「撤销上次操作」，不能重新写入任意启动命令。"
        )
    elif name == "rebuild_index":
        detail = (
            "用 search_files 做一次用户实际关心的查询，核对结果和 index 元数据；"
            "搜索会按需增量刷新索引，因此 index 时间戳本身不是唯一证据。"
        )
    elif name == "network_repair":
        if arguments.get("action") == "flush_dns":
            detail = (
                "flush_dns 只有命令退出码，DNS 解析和因特网效果不可自动验证；"
                "请用户重试原来的网络操作，仍失败就如实说「需人工确认」，不要声称网络已恢复。"
            )
        else:
            detail = (
                "renew_ip 只验证存在活动网卡，未验证因特网可达性；"
                "请用户重试原来的网络操作，仍失败就如实说「需人工确认」。"
            )
    elif name == "sfc_scan":
        detail = (
            "sfc /verifyonly 的退出码和文案在不同 Windows 版本上并不总是可靠，"
            "不要自己判断「有没有损坏」；把工具返回的原始输出转述给用户，"
            "让用户自己看输出决定是否需要进一步处理。"
        )
    elif name == "firewall_rule_lookup":
        detail = (
            "netsh 查不到同名规则时通常仍返回退出码 0，只在输出文字里说明"
            "「未找到匹配条件的规则」；不要靠退出码判断规则是否存在，"
            "把原始输出转述给用户让其自行判断。"
        )
    elif name == "set_power_plan":
        detail = (
            "用 get_power_plan_report 回读当前激活计划，确认已切到目标；"
            "电源计划的生效以回读结果为准，不要凭命令退出码声称已切换。"
            "如回读未确认，让用户自己在设置里核对。"
        )
    elif name == "restart_service":
        detail = (
            "用 get_service_status 传同样的服务名回读状态，确认是 Running；"
            "服务重启以回读为准，不要凭停止/启动退出码声称已恢复。"
            "如果执行结果里提示「启动失败」，如实告知用户服务可能停在停止状态、"
            "需要人工处理，不要含糊带过。"
        )
    elif name == "dism_scan":
        detail = (
            "DISM /ScanHealth 只读扫描的原始输出由用户自己看，不要解读退出码下结论；"
            "如果怀疑组件存储损坏需要修复，只给 /RestoreHealth 的手动步骤指引，"
            "小伴不代做（改写组件存储、不可逆）。"
        )
    elif name == "edit_hosts":
        detail = (
            "用 view_hosts 回读当前映射，确认新增/删除的条目符合用户要求、原有映射"
            "（尤其 Docker 的 host.docker.internal 等）没被误删；写入已自动备份，"
            "若 DNS 异常用「撤销上次用户操作」从备份恢复。"
        )
    elif name == "empty_recycle_bin":
        detail = (
            "执行结果里已经带回清空前后回收站的项目数/大小，以这个回读数字为准，"
            "不要只凭调用没报错就说已清空；这一步不可撤销，不要在用户没有明确"
            "要求清空回收站时主动建议或代为执行。"
        )
    else:  # open_settings
        detail = (
            "用 observe_screen 核对实际打开的系统设置页面；"
            "打开页面不代表已经修改任何系统选项，不要声称设置已改好。"
        )
    return prefix + detail
