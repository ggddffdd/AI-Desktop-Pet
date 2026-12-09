# -*- coding: utf-8 -*-
"""打包前干净源码闸门：确认 app/ 与 main.py 没有未提交的内容改动。

为什么要这道闸门：变异脚本把源码改坏后若崩在还原之前（解释器路径错、
超时、Ctrl+C），改坏的代码就留在工作区；此时打包会把它打进发布包。
harness 已有同源守卫，但并非所有变异脚本都接了 harness，所以打包前
必须独立核一次，不能只靠「跑变异的脚本自己会还原」。

放行通道：AI_DESKTOP_PET_ALLOW_DIRTY=app/x.py,main.py
用于「正在改产品文件同时要打包验证」的场景，只点名放行，不能整体关闭。
"""
import argparse
import os
import subprocess
import sys

WATCHED = ("app", "main.py")


def dirty_files(root):
    """返回 app/ 与 main.py 下有真实内容改动的路径；git 不可用时返回 None。"""
    try:
        proc = subprocess.run(
            ["git", "diff", "--numstat", "--", *WATCHED],
            cwd=root, capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    dirty = []
    for line in (proc.stdout or "").splitlines():
        parts = line.split("\t")
        # core.autocrlf 造成的 M 没有 numstat 行，天然被排除
        if len(parts) >= 3 and parts[2].strip():
            dirty.append(parts[2].strip())
    return dirty


def check(root):
    """返回 (是否放行, 脏文件列表, 已放行列表)。"""
    dirty = dirty_files(root)
    if dirty is None:
        return False, [], []
    allowed = {
        item.strip().replace("\\", "/")
        for item in os.environ.get("AI_DESKTOP_PET_ALLOW_DIRTY", "").split(",")
        if item.strip()
    }
    skipped = [p for p in dirty if p.replace("\\", "/") in allowed]
    remaining = [p for p in dirty if p.replace("\\", "/") not in allowed]
    return not remaining, remaining, skipped


def main(argv=None):
    default_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=default_root)
    args = ap.parse_args(argv)
    ok, remaining, skipped = check(os.path.abspath(args.root))
    if skipped:
        print("[源码闸门] 已按环境变量放行：%s" % ", ".join(skipped))
    if not ok:
        if remaining:
            print("[源码闸门] ✗ 以下文件有未提交的内容改动，拒绝打包：")
            for path in remaining:
                print("           %s" % path)
        else:
            print("[源码闸门] ✗ 无法通过 git 核验源码干净度，拒绝打包")
        return 1
    print("[源码闸门] ✓ app/ 与 main.py 无未提交改动")
    return 0


if __name__ == "__main__":
    sys.exit(main())
