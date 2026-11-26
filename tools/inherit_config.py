"""v0.44.0 打包配置继承：新包的 config.json 继承上一版 dist 的配置。

背景（2026-11-26 自检）：从 v0.41 起三次打包都把源码 ``config.json`` 写进新包，
冲掉了用户在运行中改的设置（供应商/模型、形象、尺寸、热键……）。根因是源码
config 只是「出厂模板」，用户设置存在旧包目录里，而打包一开始就把旧包目录
整个归档带走，再用模板覆盖。

规则：
1. 上一版 dist 里有 config.json → 新包原样继承它（逐字节相同，不改任何值）；
2. 没有上一版（首次打包）→ 才用源码模板；
3. 两个来源都过明文密钥护栏：``api_key`` 非空一律拒绝，什么都不写；
4. 上一版配置损坏（不是合法 JSON 对象）→ 拒绝，不悄悄退回模板（那等于静默清空
   用户设置），由人决定怎么处理。

只做「选来源 + 校验 + 原样复制 + 回读核对」，不解析、不合并、不补默认值——
缺的新字段由 EXE 启动时的 ensure_config 补，与用户手动升级的路径一致。

用法（由 build.ps1 调用，也可手动跑）：
    python tools/inherit_config.py --previous <旧包 config.json> \
        --template <源码 config.json> --out <新包 config.json>

退出码：0 成功；2 配置被拒（明文密钥/损坏）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys

PLAINTEXT_API_KEY = re.compile(r'"api_key"\s*:\s*"[^"]+"')
EXIT_REJECTED = 2


class ConfigRejected(Exception):
    """配置来源不可用（明文密钥或内容损坏）。"""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read(path: str) -> bytes:
    with open(path, "rb") as source:
        return source.read()


def validate_config(data: bytes, origin: str) -> dict:
    """校验一份配置内容；合格返回解析出的字典，不合格抛 ConfigRejected。"""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ConfigRejected(f"{origin} 不是 UTF-8 文本，无法当作配置使用") from exc
    if PLAINTEXT_API_KEY.search(text):
        raise ConfigRejected(f"{origin} 含明文 api_key，拒绝打包（Key 应走 key.dat）")
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise ConfigRejected(f"{origin} 不是合法的 JSON（{exc}）") from exc
    if not isinstance(parsed, dict):
        raise ConfigRejected(f"{origin} 的顶层不是 JSON 对象")
    if str(parsed.get("api_key") or "").strip():
        raise ConfigRejected(f"{origin} 的 api_key 非空，拒绝打包（Key 应走 key.dat）")
    return parsed


def inherit_config(previous: str | None, template: str | None, out_path: str) -> dict:
    """选来源、校验、原样写入并回读核对。返回可直接打印的报告。"""
    report = {
        "source": "",
        "source_kind": "",
        "sha256": "",
        "changed_keys_vs_template": [],
        "keys": 0,
    }
    data = b""
    if previous and os.path.isfile(previous):
        report["source_kind"] = "previous"
        report["source"] = os.path.abspath(previous)
        data = _read(previous)
        parsed = validate_config(data, "上一版包内配置")
    elif template and os.path.isfile(template):
        report["source_kind"] = "template"
        report["source"] = os.path.abspath(template)
        data = _read(template)
        parsed = validate_config(data, "源码模板配置")
    else:
        report["source_kind"] = "none"
        return report

    report["keys"] = len(parsed)
    report["sha256"] = _sha256(data)
    if report["source_kind"] == "previous" and template and os.path.isfile(template):
        try:
            template_parsed = validate_config(_read(template), "源码模板配置")
        except ConfigRejected:
            template_parsed = {}
        # 只报「哪些键和模板不同」的键名，不打印值（值里可能有个人设置）。
        report["changed_keys_vs_template"] = sorted(
            key for key in set(parsed) | set(template_parsed)
            if parsed.get(key) != template_parsed.get(key)
        )

    out_dir = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(out_dir, exist_ok=True)
    if os.path.isfile(out_path):
        os.remove(out_path)
    with open(out_path, "wb") as target:
        target.write(data)
    written = _read(out_path)
    if _sha256(written) != report["sha256"]:
        raise RuntimeError("配置写入后回读核对不一致，打包中止")
    return report


def _print_report(report: dict, out_path: str) -> None:
    kind = report["source_kind"]
    if kind == "none":
        print("警告：没有上一版包内配置，源码也没有 config.json，EXE 首次启动将用默认形象 xuegao")
        return
    if kind == "previous":
        print(f"已继承上一版包内配置（用户设置原样保留）：{report['source']}")
    else:
        print(f"没有上一版包内配置，已使用源码模板配置：{report['source']}")
    print(f"已写入：{os.path.abspath(out_path)}")
    print(f"共 {report['keys']} 个顶层键，SHA-256 {report['sha256'][:16]}…（已回读核对一致）")
    changed = report["changed_keys_vs_template"]
    if changed:
        shown = "、".join(changed[:12]) + ("…" if len(changed) > 12 else "")
        print(f"与源码模板不同的键（{len(changed)} 个，只列键名）：{shown}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="新包 config.json 继承上一版 dist 的配置")
    parser.add_argument("--previous", default="", help="上一版包内 config.json 路径")
    parser.add_argument("--template", default="", help="源码 config.json 路径（仅首次打包时使用）")
    parser.add_argument("--out", required=True, help="要写入的新包 config.json 路径")
    args = parser.parse_args(argv)
    try:
        report = inherit_config(args.previous or None, args.template or None, args.out)
    except ConfigRejected as exc:
        print(f"配置被拒绝：{exc}", file=sys.stderr)
        return EXIT_REJECTED
    _print_report(report, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
