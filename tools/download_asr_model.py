"""按需下载本地离线 ASR（SenseVoice）ONNX 模型，不进 git 仓库。

设计：
- 幂等：目标文件已存在且大小精确匹配则跳过，不重复下载。
- 校验：按官方 release 的字节数逐个校验，大小不符视为下载失败并清理残片。
- 原子：先写 .part，校验通过后再 os.replace，绝不留下半截模型被误加载。
- 只用 Python 标准库，避免给构建环境引入新依赖。

用法：
    python tools/download_asr_model.py                    # 下载到默认 models/ 目录
    python tools/download_asr_model.py --force            # 强制重新下载
    python tools/download_asr_model.py --dir <目录>        # 自定义目标目录（测试用）
    python tools/download_asr_model.py --files tokens.txt # 只下指定文件（测试用小文件）

退出码：0 成功；1 下载/校验失败。build.ps1 打包前调用，失败即中止打包。
"""
import argparse
import os
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DIR = ROOT / "models" / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
BASE_URL = (
    "https://hf-mirror.com/csukuangfj/"
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main/"
)
# 字节数取 hf-mirror HEAD 实测，用作完整性判据（比 hash 轻，且Release不常变）。
FILES = {
    "model.int8.onnx": 239233841,
    "tokens.txt": 315894,
}
TIMEOUT = 90
CHUNK = 1024 * 1024


def download_one(name: str, expected: int, target: Path, force: bool = False) -> None:
    """下载单个文件；已存在且大小匹配则跳过。失败清理 .part 并抛异常。"""
    dest = target / name
    if dest.is_file() and not force and dest.stat().st_size == expected:
        print("[skip] %s 已存在，大小匹配 (%d bytes)" % (name, expected), flush=True)
        return
    if dest.exists() and force:
        dest.unlink()
    part = target / (name + ".part")
    if part.exists():
        part.unlink()

    url = BASE_URL + name
    req = urllib.request.Request(url, headers={"User-Agent": "AI-Desktop-Pet/1.0"})
    print("[下载] %s <- %s" % (name, url), flush=True)
    got, next_report, started = 0, 32 * 1024 * 1024, time.time()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp, open(part, "wb") as f:
            while True:
                chunk = resp.read(CHUNK)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if got >= next_report:
                    print("  ... %.0f MB" % (got / 1048576), flush=True)
                    next_report += 32 * 1024 * 1024
    except Exception:
        if part.exists():
            part.unlink()
        raise
    if got != expected:
        if part.exists():
            part.unlink()
        raise RuntimeError(
            "%s 下载不完整：期望 %d bytes，实得 %d bytes" % (name, expected, got)
        )
    os.replace(part, dest)
    print("[完成] %s %d bytes / %.1fs" % (name, got, time.time() - started), flush=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="下载本地离线 ASR 模型（不进 git）")
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR, help="目标模型目录")
    parser.add_argument("--force", action="store_true", help="已存在也重新下载")
    parser.add_argument("--files", nargs="*", default=None, help="只下载指定文件名（默认全部）")
    args = parser.parse_args(argv)

    names = args.files or list(FILES)
    unknown = [n for n in names if n not in FILES]
    if unknown:
        print("[错误] 未知文件: %s" % ", ".join(unknown), file=sys.stderr)
        return 1

    target = args.dir.resolve()
    target.mkdir(parents=True, exist_ok=True)
    try:
        for name in names:
            download_one(name, FILES[name], target, args.force)
    except Exception as exc:
        print("[错误] %s" % exc, file=sys.stderr)
        return 1
    print("[就绪] 模型目录: %s" % target, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
