"""放量实验数据汇总：读 %LOCALAPPDATA%/AI-Desktop-Pet/memory.db 的 eval_runs 表。

用法（项目解释器 Python312）：
    python tools/eval_report.py            # 按档位汇总
    python tools/eval_report.py --all      # 逐条列出
    python tools/eval_report.py --tier L0  # 只看某档

五指标：成功率 / 平均耗时 / 平均确认次数 / 平均人工补救 / 安全触发次数。
赔本点判据：manual_remedy > confirm + plan_confirm（补救成本 > 省下的确认成本）。
"""
import argparse
import json
import os
import sqlite3
import sys

DB_PATH = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "AI-Desktop-Pet", "memory.db",
)


def fetch_rows(where="", args=()):
    if not os.path.exists(DB_PATH):
        print(f"数据库不存在：{DB_PATH}\n（新版 EXE 至少启动过一次才会建 eval_runs 表）")
        sys.exit(1)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "eval_runs" not in tables:
            print("eval_runs 表不存在——v0.8.0 EXE 至少启动过一次才会自动建表。")
            sys.exit(1)
        return con.execute(
            "SELECT * FROM eval_runs " + where + " ORDER BY id", args
        ).fetchall()
    finally:
        con.close()


def summarize(rows):
    n = len(rows)
    if n == 0:
        return None
    completed = sum(1 for r in rows if r["status"] == "completed")
    return {
        "任务数": n,
        "成功率": f"{completed / n:.0%}",
        "平均耗时s": round(sum(r["duration"] for r in rows) / n, 1),
        "平均确认次数": round(sum(r["confirm_count"] + r["plan_confirm_count"] for r in rows) / n, 1),
        "平均人工补救": round(sum(r["manual_remedy_count"] for r in rows) / n, 2),
        "安全触发": sum(r["safety_count"] for r in rows),
        "平均动作数": round(sum(r["action_count"] for r in rows) / n, 1),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="逐条列出")
    ap.add_argument("--tier", default="", help="只看某档，如 L0")
    args = ap.parse_args()

    where, params = "", ()
    if args.tier:
        where, params = "WHERE tier = ?", (args.tier,)
    rows = [dict(r) for r in fetch_rows(where, params)]
    if not rows:
        print("eval_runs 表为空——还没有任务跑完。")
        return 0

    tiers = sorted({r["tier"] for r in rows})
    print(f"数据库：{DB_PATH}   共 {len(rows)} 条\n")
    header = ["档位"] + list(summarize(rows).keys())
    print(" | ".join(header))
    for tier in tiers:
        s = summarize([r for r in rows if r["tier"] == tier])
        print(" | ".join([tier] + [str(v) for v in s.values()]))

    # 赔本点：人工补救次数 > 确认框总次数
    losers = [r for r in rows if r["manual_remedy_count"] > r["confirm_count"] + r["plan_confirm_count"]]
    if losers:
        print(f"\n⚠ 赔本点（补救 > 确认）{len(losers)} 条：")
        for r in losers:
            print(f"  task#{r['task_id']} tier={r['tier']} 补救{r['manual_remedy_count']} vs 确认{r['confirm_count']+r['plan_confirm_count']} status={r['status']} err={r['error'][:60]}")
    else:
        print("\n无赔本点（每档补救成本 ≤ 确认成本）。")

    if args.all:
        print("\n逐条记录：")
        for r in rows:
            perm = ""
            try:
                snap = json.loads(r["permissions_json"])
                perm = " ".join(k for k, v in sorted(snap.items()) if v is True)
            except Exception:
                pass
            print(f"  #{r['id']} task#{r['task_id']} {r['tier']} status={r['status']} "
                  f"耗时{r['duration']:.0f}s 确认{r['confirm_count']}+{r['plan_confirm_count']} "
                  f"安全{r['safety_count']} 补救{r['manual_remedy_count']} 动作{r['action_count']}")
            if perm:
                print(f"      开关: {perm}")
            if r["error"]:
                print(f"      err: {r['error'][:120]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
