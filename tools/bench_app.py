# -*- coding: utf-8 -*-
"""基线测量：启动耗时、内存、空闲 CPU；``--asr`` 另量转写模型加载。

用法（项目解释器）：
    python tools/bench_app.py                # 启动桌宠，量完自动关掉
    python tools/bench_app.py --json         # 机器可读输出
    python tools/bench_app.py --asr          # 只量子模型加载耗时与内存增量
    python tools/bench_app.py --idle-seconds 20 --warmup 5

安全边界：
- 子进程的 LOCALAPPDATA 指向临时目录，memory.db / files.db / key.dat 都不碰
  开发机上的真实数据；config.json 只读。
- 只结束自己启动的那个进程（按 Popen 句柄），绝不 taskkill 名字匹配。
- 桌宠已在运行时，新进程会走单实例转发后直接退出；本工具会如实报「已有实例」
  并让人先退出桌宠，不会去杀它。
- ``--asr`` 在子进程里加载模型，量完即退；不联网、不写索引。
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MARK_ENV = "AI_DESKTOP_PET_BENCH_MARK"


def _python():
    return sys.executable or "python"


def _child_env(data_dir, mark_path=None):
    env = dict(os.environ)
    env["LOCALAPPDATA"] = data_dir
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop(MARK_ENV, None)
    if mark_path:
        env[MARK_ENV] = mark_path
    return env


def _read_mark(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def bench_startup(args):
    """启动一次桌宠，返回启动秒数、内存与空闲 CPU；失败返回带 error 的字典。"""
    import psutil

    with tempfile.TemporaryDirectory(prefix="adp_bench_") as tmp:
        mark = os.path.join(tmp, "ui_ready.json")
        started = time.perf_counter()
        proc = subprocess.Popen(
            [_python(), "main.py"], cwd=ROOT, env=_child_env(tmp, mark),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            deadline = started + float(args.startup_timeout)
            while time.perf_counter() < deadline:
                if os.path.isfile(mark) and not os.path.getsize(mark) == 0:
                    break
                if proc.poll() is not None:
                    return {
                        "error": "桌宠进程提前退出（很可能已有一个实例在运行）",
                        "exit_code": proc.returncode,
                    }
                time.sleep(0.02)
            else:
                return {"error": f"{args.startup_timeout:.0f} 秒内没等到界面显示标记",
                        "hint": "先退出正在运行的桌宠再测"}
            ready = time.perf_counter() - started
            try:
                process = psutil.Process(proc.pid)
            except psutil.Error as exc:
                return {"error": f"量不到子进程：{exc}"}
            time.sleep(max(0.0, float(args.warmup)))
            rss = process.memory_info().rss
            cpu_before = process.cpu_times()
            sample_started = time.perf_counter()
            time.sleep(max(1.0, float(args.idle_seconds)))
            elapsed = max(1e-6, time.perf_counter() - sample_started)
            cpu_after = process.cpu_times()
            cpu_seconds = ((cpu_after.user + cpu_after.system)
                           - (cpu_before.user + cpu_before.system))
            return {
                "startup_seconds": ready,
                "rss_mb": rss / (1024 * 1024),
                "idle_cpu_percent": cpu_seconds / elapsed * 100.0,
                "idle_seconds": elapsed,
                "pid": proc.pid,
            }
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)


def bench_asr(args):
    """子进程里加载转写模型，量加载耗时与 RSS 增量。"""
    code = (
        "import json, time\n"
        "import app.local_asr as la\n"
        "import psutil\n"
        "p = psutil.Process()\n"
        "before = p.memory_info().rss\n"
        "t0 = time.perf_counter()\n"
        "asr = la.SenseVoiceAsr(num_threads=la.asr_threads())\n"
        "asr.load()\n"
        "load = time.perf_counter() - t0\n"
        "after = p.memory_info().rss\n"
        "print(json.dumps({'load_seconds': load,"
        " 'rss_before_mb': before / 1048576.0,"
        " 'rss_after_mb': after / 1048576.0,"
        " 'rss_delta_mb': (after - before) / 1048576.0}))\n"
    )
    with tempfile.TemporaryDirectory(prefix="adp_bench_asr_") as tmp:
        started = time.perf_counter()
        proc = subprocess.run(
            [_python(), "-c", code], cwd=ROOT, env=_child_env(tmp),
            capture_output=True, text=True, encoding="utf-8", timeout=180,
        )
        total = time.perf_counter() - started
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        return {"error": "转写模型加载失败", "detail": detail[-1] if detail else ""}
    try:
        payload = json.loads((proc.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": "量测输出无法解析", "stdout": (proc.stdout or "")[-300:]}
    payload["process_seconds"] = total
    return payload


def render(payload):
    if "error" in payload:
        lines = [f"失败：{payload['error']}"]
        if payload.get("hint"):
            lines.append("提示：" + payload["hint"])
        if payload.get("detail"):
            lines.append("详情：" + str(payload["detail"]))
        return "\n".join(lines)
    if "startup_seconds" in payload:
        return "\n".join([
            f"启动到界面可见：{payload['startup_seconds']:.2f} 秒",
            f"常驻内存 RSS：{payload['rss_mb']:.0f} MB",
            f"空闲 CPU：{payload['idle_cpu_percent']:.1f}%（{payload['idle_seconds']:.0f} 秒平均，单核口径）",
        ])
    return "\n".join([
        f"转写模型加载：{payload['load_seconds']:.2f} 秒（含解释器与依赖导入共 "
        f"{payload.get('process_seconds', 0):.2f} 秒）",
        f"加载后内存增量：{payload['rss_delta_mb']:.0f} MB"
        f"（{payload['rss_before_mb']:.0f} → {payload['rss_after_mb']:.0f} MB）",
    ])


def main(argv=None):
    parser = argparse.ArgumentParser(description="小伴基线测量")
    parser.add_argument("--startup-timeout", type=float, default=60.0)
    parser.add_argument("--warmup", type=float, default=3.0,
                        help="界面出现后再等几秒才读内存（默认 3）")
    parser.add_argument("--idle-seconds", type=float, default=10.0,
                        help="空闲 CPU 采样时长（默认 10）")
    parser.add_argument("--asr", action="store_true", help="只量转写模型加载")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    payload = bench_asr(args) if args.asr else bench_startup(args)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render(payload))
    return 0 if "error" not in payload else 2


if __name__ == "__main__":
    sys.exit(main())
