# -*- coding: utf-8 -*-
"""回放动作分段计时记录（v1.0.34）：按动作输出各阶段 p50 / p95。

用法（纯标准库，只读）::

    python tools/replay_timings.py                    # 默认目录最近 500 条
    python tools/replay_timings.py --last 100
    python tools/replay_timings.py --file path/to/2026-12-19.jsonl
    python tools/replay_timings.py --since 2026-12-15

记录来自 ``%LOCALAPPDATA%\\AI-Desktop-Pet\\timings\\YYYY-MM-DD.jsonl``
（可用环境变量 PET_TIMINGS_DIR 覆盖），每条是一行动作分段毫秒时间戳。
"""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app import timing  # noqa: E402

STAGES_SHOWN = ("total", "prep", "confirm", "exec", "verify", "reply")


def percentile(values, q):
    """最近秩百分位（纯函数）：空列表返回 None。"""
    items = sorted(int(v) for v in values if v is not None)
    if not items:
        return None
    if len(items) == 1:
        return items[0]
    # 线性插值（与常见 p50/p95 口径一致）
    pos = (len(items) - 1) * float(q)
    low = int(pos)
    high = min(low + 1, len(items) - 1)
    frac = pos - low
    return int(round(items[low] + (items[high] - items[low]) * frac))


def collect_files(path):
    """把 --file 参数变成文件列表：文件原样返回；目录取 *.jsonl 按名排序。"""
    if not path:
        path = timing.timings_dir()
    if os.path.isfile(path):
        return [path]
    if os.path.isdir(path):
        names = sorted(n for n in os.listdir(path) if n.endswith(".jsonl"))
        return [os.path.join(path, n) for n in names]
    return []


def load_records(files, since=None):
    records = []
    for path in files:
        base = os.path.basename(path)
        if since and base[:10] < since:
            continue
        records.extend(timing.read_records(path))
    return records


def summarize(records):
    """按动作名聚合各阶段耗时 -> {action: {stage: {count, p50, p95}}}（纯函数）。"""
    grouped = {}
    for record in records or []:
        if not isinstance(record, dict):
            continue
        action = str(record.get("action") or "(unknown)")
        grouped.setdefault(action, []).append(timing.stage_durations(record))
    summary = {}
    for action, rows in grouped.items():
        stages = {}
        for stage in STAGES_SHOWN:
            values = [row.get(stage) for row in rows if row.get(stage) is not None]
            if not values:
                continue
            stages[stage] = {
                "count": len(values),
                "p50": percentile(values, 0.50),
                "p95": percentile(values, 0.95),
            }
        summary[action] = stages
    return summary


def format_table(summary):
    """渲染成可读文本表（纯函数）。"""
    if not summary:
        return "（没有计时记录）"
    lines = []
    header = "%-18s %-10s %6s %7s %7s" % ("动作", "阶段", "条数", "p50(ms)", "p95(ms)")
    lines.append(header)
    lines.append("-" * len(header))
    ordered = sorted(summary.items(), key=lambda kv: (-kv[1].get("total", {}).get("p50", 0), kv[0]))
    for action, stages in ordered:
        for stage in STAGES_SHOWN:
            item = stages.get(stage)
            if not item:
                continue
            label = timing.STAGE_LABELS.get(stage, stage)
            lines.append("%-18s %-10s %6d %7d %7d" % (
                action[:18], label[:10], item["count"], item["p50"], item["p95"],
            ))
        lines.append("")
    return "\n".join(lines).rstrip()


def main(argv=None):
    parser = argparse.ArgumentParser(description="回放小伴动作分段计时（只读）")
    parser.add_argument("--file", default="", help="JSONL 文件或目录（默认 timings 目录）")
    parser.add_argument("--last", type=int, default=500, help="只取最近 N 条（0 = 全部）")
    parser.add_argument("--since", default="", help="只取该日期（YYYY-MM-DD）及之后的文件")
    args = parser.parse_args(argv)
    files = collect_files(args.file)
    records = load_records(files, since=(args.since or "").strip() or None)
    if args.last and args.last > 0:
        records = records[-args.last:]
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    print("记录数：%d（文件 %d 个）" % (len(records), len(files)))
    print(format_table(summarize(records)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
