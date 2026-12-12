"""能力评测集命令行入口。

用法（用项目解释器 Python312）：
    python tools/eval_suite.py                      # 跑全套只读用例
    python tools/eval_suite.py --only sys_cpu_mem   # 只跑指定用例（可多次）
    python tools/eval_suite.py --list               # 看有哪些用例
    python tools/eval_suite.py --record             # 真跑并录制模型响应
    python tools/eval_suite.py --replay             # 用录制回放跑（不花 token）
    python tools/eval_suite.py --history            # 看跨版本历史

判定口径（详见 app/eval_suite.py）：
- must_tools 没调到 → 失败（模型凭空编数字）；
- 副作用动作被拒绝的动作出现意外项 → 失败（跑偏了）；
- 零工具调用却宣称「已完成」→ 失败（假完成）；
- expect_action：没有带着指定参数去尝试指定动作 → 失败（只追问不干活、
  或带着转写错字去开不存在的软件）。动作本身一律被拦下，不改电脑；
- 关键词未命中 → 只警告，不否决（措辞自由度大，硬卡必 flaky）。

只读任务：全程不改电脑状态，可反复跑。标了 requires_apps 的用例在本机没装
对应应用时跳过，不记失败。
"""
import argparse
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

DB_PATH = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "AI-Desktop-Pet", "eval_suite.db",
)
REPLAY_DIR = os.path.join(ROOT, "tools", "eval_replay")


def main(argv=None):
    parser = argparse.ArgumentParser(description="小伴能力评测集")
    parser.add_argument("--only", action="append", default=[],
                        help="只跑指定用例 id（可重复）")
    parser.add_argument("--tag", action="append", default=[],
                        help="只跑带这些标签之一的用例，可重复（如 --tag voice --tag control）")
    parser.add_argument("--list", action="store_true", help="列出用例")
    parser.add_argument("--record", action="store_true", help="真跑并录制模型响应")
    parser.add_argument("--replay", action="store_true", help="用录制文件回放")
    parser.add_argument("--history", action="store_true", help="看历史运行记录")
    parser.add_argument("--no-save", action="store_true", help="不写库")
    parser.add_argument("--timeout", type=int, default=0, help="单例超时（秒）")
    parser.add_argument("--legacy-voice", action="store_true",
                        help="语音用例按改造前的行为跑（不跳过意图分类、不带语音转写铁律），"
                             "用来和默认跑法对比通过率")
    parser.add_argument("--pause", type=float, default=3.0,
                        help="两条用例之间隔多少秒，给接口限流留余量（默认 3；0 = 不等）")
    parser.add_argument("--rate-limit-wait", type=float, default=20.0,
                        help="遇到接口限流（HTTP 429）后等多少秒再重试，逐次翻倍（默认 20）")
    parser.add_argument("--rate-limit-retries", type=int, default=3,
                        help="同一条用例因限流最多重试几次（默认 3）")
    args = parser.parse_args(argv)

    from PySide6.QtWidgets import QApplication

    from app import config as cfg
    from app import eval_runner
    from app.eval_suite import CASES

    if args.list:
        print(f"共 {len(CASES)} 条只读用例：")
        for case in CASES:
            tools = "、".join(case.must_tools) or "(不需要工具)"
            print(f"  {case.case_id:<26} {'[语音] ' if case.voice else ''}{case.prompt}")
            print(f"  {'':<26} 必须调用: {tools}  标签: {','.join(case.tags)}")
            for group in (case.expect_action, case.expect_action_any):
                for tool, argument, value in group:
                    shown = value if isinstance(value, str) else "/".join(value)
                    print(f"  {'':<26} 必须尝试: {tool}({argument}={shown})")
        return 0

    if args.history:
        rows = eval_runner.suite_history(DB_PATH, limit=20)
        if not rows:
            print(f"还没有历史记录（{DB_PATH}）")
            return 0
        print(f"{'时间':<20} {'版本':<10} {'模型':<20} {'通过/总数':<10} 耗时")
        import datetime
        for row in rows:
            stamp = datetime.datetime.fromtimestamp(row["started_at"]).strftime("%m-%d %H:%M:%S")
            rate = f"{row['passed']}/{row['total']}"
            print(f"{stamp:<20} {row['version']:<10} {row['model'][:18]:<20} {rate:<10} {row['duration']:.0f}s")
        # 相邻两次对比：这版比上版强了还是弱了
        if len(rows) >= 2:
            new, old = rows[0], rows[1]
            delta = new["passed"] - old["passed"]
            arrow = "↑" if delta > 0 else ("↓" if delta < 0 else "=")
            print(f"\n最新对比上一版：{old['passed']} → {new['passed']}  ({arrow}{abs(delta)})")
        return 0

    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)

    wanted_tags = {str(tag).strip() for tag in args.tag if str(tag).strip()}
    if wanted_tags:
        # 按标签选用例，免得手敲用例名：第一次对照跑就因为 id 打错一个字母少跑了一条。
        args.only = [case.case_id for case in CASES
                     if wanted_tags & set(case.tags) or case.case_id in args.only]
    if args.only:
        args.only = list(dict.fromkeys(args.only))

    conf = cfg.load()
    model = str((conf.get("ai") or {}).get("model") or "")
    version = eval_runner.load_version(ROOT)

    record_dir = REPLAY_DIR if args.record else None
    replay_dir = REPLAY_DIR if args.replay else None
    if args.replay and not os.path.isdir(REPLAY_DIR):
        print(f"没有录制素材：{REPLAY_DIR}\n先跑一次 --record")
        return 2

    def progress(index, total, case_id):
        print(f"  [{index}/{total}] {case_id} …", flush=True)

    def notice(text):
        print(f"  ! {text}", flush=True)

    backend = "回放" if replay_dir else ("真跑+录制" if record_dir else "真跑")
    if args.legacy_voice:
        backend += "（语音用例按改造前行为）"
    print(f"评测集：{len(args.only) or '全部'} 条  版本 {version}  模型 {model}  模式 {backend}\n")
    try:
        results, summary = eval_runner.run_suite(
            case_ids=args.only or None,
            base_config=conf,
            replay_dir=replay_dir,
            record_dir=record_dir,
            db_path=None if args.no_save else DB_PATH,
            version=version,
            model=model,
            step_timeout=args.timeout or None,
            progress=progress,
            legacy_voice=args.legacy_voice,
            pause=max(0.0, args.pause),
            rate_limit_retries=max(0, args.rate_limit_retries),
            rate_limit_wait=max(1.0, args.rate_limit_wait),
            notice=notice,
        )
    except ValueError as exc:
        print(f"无法运行：{exc}")
        return 2
    print()
    print(eval_runner.render_text(results, summary))
    if summary.get("saved"):
        print(f"\n已存库：{DB_PATH}（--history 看跨版本对比）")
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
