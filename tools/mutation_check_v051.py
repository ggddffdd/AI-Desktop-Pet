# -*- coding: utf-8 -*-
"""v0.51.0 变异必红：open_chat_conversation 专用动作。

用完即删。每条变异：改源码 → 目标测试必须红 → 还原 → 断言还原后全绿。
覆盖：会话列区域、注册档位、权限闸、唯一命中、几何护栏、标题栏验收。
"""
import shutil
import subprocess
import sys

sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parent))
from _mutation_locate import resolve_mutation_path  # noqa: E402
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

TESTS = ["tests.test_v051_open_chat", "tests.test_brain_only_cut"]

# (变异文件, 备份后缀, 旧串, 新串, 必红测试, 说明)
MUTATIONS = [
    # A1: chat-list 区域宽度从 38% 改成 95%（把聊天正文也圈进来）→ 区域判据红
    ("app/screen_text.py", ".bak-v051a1",
     '        return (x, top, max(1, int(w * 0.38)), max(1, h - (top - y)))',
     '        return (x, top, max(1, int(w * 0.95)), max(1, h - (top - y)))',
     "tests.test_v051_open_chat", "A1 会话列宽度放到 95%（含正文）"),
    # A2: chat-list 起始 y 从 12% 改成 0（搜索框也圈进来）→ 区域判据红
    ("app/screen_text.py", ".bak-v051a2",
     '        top = y + max(1, int(h * 0.12))',
     '        top = y + max(1, int(h * 0.00))',
     "tests.test_v051_open_chat", "A2 会话列从顶部起（含搜索框）"),
    # B1: 注册从 high 改成 normal（去掉逐项确认）→ 注册判据红
    ("app/capabilities.py", ".bak-v051b1",
     '    "open_chat_conversation": ("high", "input", False),',
     '    "open_chat_conversation": ("normal", "window", False),',
     "tests.test_v051_open_chat", "B1 风险档从 high 降到 normal"),
    # B2: 从 UI 动作集合移除（绕过 ui_mode=off 闸）→ 注册判据红
    # ⚠️ `app/actions.py` 里也有同名的一行，但那是「全部动作总表」，不是权限闸。
    # 老脚本只写行内容，定位器把 0 命中的锚重定位到了 actions.py，改的是错误的地方
    # （所以「改坏仍绿」——闸门其实没被动过）。这里锚 `_UI_ACTIONS` 整个集合，
    # 让替换只发生在 capabilities.py 的权限闸上，且真的把动作删掉。
    ("app/capabilities.py", ".bak-v051b2",
     '_UI_ACTIONS = frozenset({\n'
     '    "send_hotkey", "read_ui_tree", "diagnose_uia", "find_text_on_screen", "ui_read_control",\n'
     '    "ui_click", "ui_select", "ui_fill", "mouse_click", "mouse_scroll", "mouse_drag",\n'
     '    "mouse_double_click", "mouse_right_click", "open_chat_conversation",\n'
     '    "search_chat_conversation", "click_text_in_window",\n'
     '})',
     '_UI_ACTIONS = frozenset({  # MUTATION：open_chat_conversation 移出 UI 闸门\n'
     '    "send_hotkey", "read_ui_tree", "diagnose_uia", "find_text_on_screen", "ui_read_control",\n'
     '    "ui_click", "ui_select", "ui_fill", "mouse_click", "mouse_scroll", "mouse_drag",\n'
     '    "mouse_double_click", "mouse_right_click",\n'
     '    "search_chat_conversation", "click_text_in_window",\n'
     '})',
     "tests.test_v051_open_chat", "B2 移出 UI 动作集合"),
    # B3: 权限闸失明（不再吃 allow_mouse_click）→ 闸门测试红
    ("app/capabilities.py", ".bak-v051b3",
     '            "open_chat_conversation": self.allow_mouse_click,',
     '            "open_chat_conversation": True,',
     "tests.test_v051_open_chat", "B3 权限闸失明"),
    # B4: 工具规格改成不写「不发送」承诺 → 规格判据红
    ("app/capabilities.py", ".bak-v051b4",
     'never come from the model. Opens the conversation only — it never types or sends',
     'never come from the model. Opens the conversation only — it can also send',
     "tests.test_v051_open_chat", "B4 规格删掉「不发送」承诺"),
    # C1: 确认框文案删掉「不发送」→ 文案判据红
    ("app/ui_actions.py", ".bak-v051c1",
     '        f"（只在会话列找、唯一命中才点开；只打开会话，不输入、不发送任何消息）",',
     '        f"（只在会话列找、唯一命中才点开）",',
     "tests.test_v051_open_chat", "C1 确认框删「不发送」承诺"),
    # C2: 唯一命中判据反了（歧义也放行）→ 歧义测试红
    ("app/ui_actions.py", ".bak-v051c2",
     '''    if found["ambiguous"]:
        raise ValueError(
            f"会话列里有不止一处像「{value['name']}」的名字，分不清要打开哪个；没有点击任何东西"
        )''',
     '''    if False:
        raise ValueError(
            f"会话列里有不止一处像「{value['name']}」的名字，分不清要打开哪个；没有点击任何东西"
        )''',
     "tests.test_v051_open_chat", "C2 歧义也放行"),
    # C3: 几何护栏拿掉（直接点）→ 护栏测试红
    ("app/ui_actions.py", ".bak-v051c3",
     '''    reason = coord_guard.guard_point(x, y, geometry)
    if reason:
        raise ValueError(f"会话位置被几何护栏拒绝：{reason}；没有点击任何东西")''',
     '''    reason = None''',
     "tests.test_v051_open_chat", "C3 几何护栏拿掉"),
    # C3b: v0.52.0 找不到时列出相近名字的提示删掉 → 判据测试红
    ("app/ui_actions.py", ".bak-v051c3b",
     '        detail = f"画面里认到的相近名字是：{seen}。" if seen else "画面里没读到相近文字。"',
     '        detail = ""',
     "tests.test_v052_wechat_routing", "C3b 删掉相近名字提示"),
    # C4: 找字区域从 chat-list 改成 full（正文同名会干扰）→ happy path 区域断言红
    # v0.52.0 helper 里有同形态代码，定位串带 initial 前缀精确命中执行体那一处。
    ("app/ui_actions.py", ".bak-v051c4",
     '    initial = _scan_window(fp["hwnd"])\n    scan, found, scrolled = _locate_chat_with_scroll(\n        fp["hwnd"], value["name"], initial["bounds"], initial\n    )',
     '    initial = _scan_window(fp["hwnd"])\n    found = screen_text.locate(initial, value["name"], region=None)\n    scrolled = 0\n    scan = initial',
     "tests.test_v051_open_chat", "C4 查找范围放到整窗"),
    # C5: 标题栏验收改成「默认就算成功」→ 未确认测试红（3 次都没认出也不报失败）
    ("app/ui_actions.py", ".bak-v051c5",
     '单次读不出，最多复扫 3 次（间隔 0.5s）再判未确认——不无限重试、不谎报成功。\n    opened, title_note = False, ""',
     '单次读不出，最多复扫 3 次（间隔 0.5s）再判未确认——不无限重试、不谎报成功。\n    opened, title_note = True, ""',
     "tests.test_v051_open_chat", "C5 标题栏验收默认报成功"),
    # C6: 标题栏验收从「重试 3 次」改成只扫 1 次 → 单次漏读恢复测试红
    ("app/ui_actions.py", ".bak-v051c6",
     '单次读不出，最多复扫 3 次（间隔 0.5s）再判未确认——不无限重试、不谎报成功。\n    opened, title_note = False, ""\n    try:\n        time.sleep(0.8)\n        for attempt in range(3):',
     '单次读不出，最多复扫 3 次（间隔 0.5s）再判未确认——不无限重试、不谎报成功。\n    opened, title_note = False, ""\n    try:\n        time.sleep(0.8)\n        for attempt in range(1):',
     "tests.test_v051_open_chat", "C6 标题栏验收不重试"),
    # D1: 判据文件把动作从只读分区反向塞回（模拟少接线）→ brain_only 计数红
    ("tests/test_brain_only_cut.py", ".bak-v051d1",
     '    "open_chat_conversation",  # v0.51.0：打开会话（写类：会点开）\n',
     '',
     "tests.test_brain_only_cut", "D1 分区漏登记 open_chat_conversation"),
]


def run(module):
    r = subprocess.run(
        [PY, "-m", "unittest", module],
        cwd=ROOT, capture_output=True, text=True, timeout=600,
    )
    return r.returncode


def main():
    failures = []
    for rel, bak, old, new, target, label in MUTATIONS:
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
            rc = run(target)
            if rc == 0:
                failures.append(f"{label}: 变异后 {target} 仍全绿 → 假绿，判据失效！")
            else:
                print(f"[PASS] {label}: {target} 变红")
        finally:
            shutil.copy2(backup, path)
            backup.unlink(missing_ok=True)
        if run(target) != 0:
            failures.append(f"{label}: 还原后 {target} 仍红 → 还原失败！")
    print()
    if failures:
        print("=== 变异检查失败 ===")
        for f in failures:
            print(" -", f)
        sys.exit(1)
    print(f"=== 变异检查全部通过：{len(MUTATIONS)}/{len(MUTATIONS)} 全红全绿 ===")


if __name__ == "__main__":
    main()
