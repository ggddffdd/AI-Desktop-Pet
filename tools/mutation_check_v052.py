# -*- coding: utf-8 -*-
"""v0.52.0 变异必红：微信三病灶修复（自动滚动 + 提示词路由 + 置前台兜底）。

每条变异：改源码 → 目标测试必须红 → 还原 → 断言还原后全绿。
用完即删。变异脚本绝不调用 git restore。
"""
import shutil
import subprocess
import sys

sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parent))
from _mutation_locate import resolve_mutation_path  # noqa: E402
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
TEST = "tests.test_v052_wechat_routing"

# (变异文件, 备份后缀, 旧串, 新串, 说明)
MUTATIONS = [
    # A1: 回顶 wheel_dist 从 60 改成 -2（不再回顶）→ 首屏命中测试红
    ("app/ui_actions.py", ".bak-v052a1",
     '        _scroll_chat_list((sx, sy), 60 if steps == 0 else -2)',
     '        _scroll_chat_list((sx, sy), -2)',
     "A1 首滚不回顶"),
    # A2: 滚动上限从 12 改成 0（不滚）→ 上限测试红
    ("app/ui_actions.py", ".bak-v052a2",
     '_CHAT_LIST_SCROLL_MAX = 12',
     '_CHAT_LIST_SCROLL_MAX = 0',
     "A2 滚动上限归零"),
    # A3: 歧义判据短路（ambiguous 也继续滚）→ 歧义停手测试红
    ("app/ui_actions.py", ".bak-v052a3",
     '    while not found["found"] and not found["ambiguous"] and steps < _CHAT_LIST_SCROLL_MAX:',
     '    while not found["found"] and steps < _CHAT_LIST_SCROLL_MAX:',
     "A3 歧义不停止滚动"),
    # A4: 滚动坐标从会话列中心改成整窗左上角 → 坐标判据红
    ("app/ui_actions.py", ".bak-v052a4",
     '        _scroll_chat_list((sx, sy), 60 if steps == 0 else -2)',
     '        _scroll_chat_list((0, 0), 60 if steps == 0 else -2)',
     "A4 滚动坐标改成窗口左上角"),
    # A5: 相近名字提示删掉 → 判据红
    # 这行在 open_chat_conversation 与 search_chat_conversation 里各有一份
    # （v0.61 加搜索后复制过来的）。带上各自独有的下一行 detail 文案，
    # 把锚钉在「会话列」那一处，否则原文不唯一、定位器无法判定该改哪里。
    ("app/ui_actions.py", ".bak-v052a5",
     '        seen = "、".join(c["text"] for c in found.get("candidates", [])[:5] if c.get("text"))\n'
     '        detail = f"画面里认到的相近名字是：{seen}。" if seen else "画面里没读到相近文字。"',
     '        seen = ""\n'
     '        detail = f"画面里认到的相近名字是：{seen}。" if seen else "画面里没读到相近文字。"',
     "A5 相近名字提示删掉"),
    # B1: 提示词切窗口铁律删掉 → 路由判据红
    ("app/ai_client.py", ".bak-v052b1",
     '    "切窗口铁律（v0.52.0）：focus_app 只支持计算器/资源管理器/记事本/画图四个内置应用，微信、QQ、浏览器等"',
     '    "切窗口说明（v0.52.0）：焦点应用支持多种Windows软件，微信、QQ、浏览器等"',
     "B1 提示词切窗口铁律退化"),
    # B2: 提示词自动滚动句删掉 → 自滚判据红
    ("app/ai_client.py", ".bak-v052b2",
     '    "它会自己在会话列从顶到底滚动查找；找不到通常是名字不一致，把画面里认到的相近名字告诉用户核对，别甩给用户手动滚。"',
     '    "它只在当前可见会话列里查找；找不到就让用户自己滚动列表。"',
     "B2 提示词自滚说明退化"),
    # C1: 置前台兜底退化成裸抛 → 可读提示测试红
    ("app/actions.py", ".bak-v052c1",
     '''    try:
        win32gui.SetForegroundWindow(hwnd)
        return
    except Exception:
        pass  # 前台锁：后台进程不能强行抢前台，下面先复核再给可读退路''',
     '''    win32gui.SetForegroundWindow(hwnd)
    return''',
     "C1 置前台兜底退化成裸抛"),
    # C2: 复核前台状态的分支拿掉 → 已在前台却抛错的测试红
    ("app/actions.py", ".bak-v052c2",
     '''        if win32gui.GetForegroundWindow() == hwnd:
            return  # 抛了错但窗口其实已在最前，视为成功''',
     '''        if False:
            return''',
     "C2 前台复核分支失明"),
]


def run(module):
    r = subprocess.run(
        [PY, "-m", "unittest", module],
        cwd=ROOT, capture_output=True, text=True, timeout=600,
    )
    return r.returncode


def main():
    failures = []
    for rel, bak, old, new, label in MUTATIONS:
        path = Path(resolve_mutation_path(ROOT, rel, old))
        backup = path.with_suffix(path.suffix + bak)
        shutil.copy2(path, backup)
        text = path.read_text(encoding="utf-8")
        count = text.count(old)
        if count != 1:
            backup.unlink(missing_ok=True)
            failures.append(f"{label}: 定位串命中 {count} 次（期望 1），脚本有误")
            continue
        path.write_text(text.replace(old, new), encoding="utf-8")
        try:
            rc = run(TEST)
            if rc == 0:
                failures.append(f"{label}: 变异后 {TEST} 仍全绿 → 假绿，判据失效！")
            else:
                print(f"[PASS] {label}: {TEST} 变红")
        finally:
            shutil.copy2(backup, path)
            backup.unlink(missing_ok=True)
        if run(TEST) != 0:
            failures.append(f"{label}: 还原后 {TEST} 仍红 → 还原失败！")
    print()
    if failures:
        print("=== 变异检查失败 ===")
        for f in failures:
            print(" -", f)
        sys.exit(1)
    print(f"=== 变异检查全部通过：{len(MUTATIONS)}/{len(MUTATIONS)} 全红全绿 ===")


if __name__ == "__main__":
    main()
