# -*- coding: utf-8 -*-
"""变异脚本共用的定位器：按「变异原文」找文件，不再写死路径（v0.56 S1 配套）。

背景：拆分 ai_client.py 等大文件时，代码会搬到 app/brain/ 等新模块；旧变异脚本
写死 "app/ai_client.py"，原文搬走后会报「变异点数量 0」。

规则（保守，绝不猜）：
1. 原文在登记文件里恰好 1 处 → 用登记文件（与旧行为完全一致）。
2. 否则在 app/ 与根目录 *.py 中找：全项目恰好 1 个文件、且该文件内恰好 1 处 →
   用那个文件，并打印「已重定位」提示。
3. 其余情况（0 处或多处）→ 返回登记文件，由脚本原有的计数检查照常报错。
比较时统一把 CRLF 视为 LF，与 v044+ 脚本的规范化一致。
"""
import os

_SKIP_DIRS = {"__pycache__", ".git", "dist", "build", ".venv", "venv"}


def _norm(text):
    return text.replace("\r\n", "\n")


def _read(path):
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
        return _norm(raw.decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError):
        return None


def _candidates(root):
    yield from (
        os.path.join(root, name) for name in os.listdir(root) if name.endswith(".py")
    )
    for base, dirs, files in os.walk(os.path.join(root, "app")):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for name in files:
            if name.endswith(".py"):
                yield os.path.join(base, name)


def resolve_mutation_path(root, rel, old):
    """返回变异应作用的绝对路径；见模块说明。"""
    root = str(root)
    registered = os.path.join(root, rel)
    needle = _norm(old)
    text = _read(registered)
    if text is not None and text.count(needle) == 1:
        return registered
    hits = []
    for path in _candidates(root):
        body = _read(path)
        if body is not None and needle in body:
            hits.append((path, body.count(needle)))
    if len(hits) == 1 and hits[0][1] == 1:
        moved = hits[0][0]
        print(f"  [RELOCATED] {rel} -> {os.path.relpath(moved, root)}")
        return moved
    return registered
