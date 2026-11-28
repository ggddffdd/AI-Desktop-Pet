# -*- coding: utf-8 -*-
"""v0.62.0 变异必红：click_text_in_window 看图点字一步式。

用完即删。每条变异：改源码 → 目标测试必须红 → 还原 → 断言还原后全绿。
覆盖：schema 无坐标、危险词拒绝、高风险档、权限闸、点后核对三档。
"""
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mutation_locate import resolve_mutation_path  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

TESTS = ["tests.test_v062_click_text", "tests.test_brain_only_cut"]

# (变异文件, 备份后缀, 旧串, 新串, 必红测试, 说明)
MUTATIONS = [
    # B1: 风险档 high→normal（去掉逐项确认）→ 注册判据红
    ("app/capabilities.py", ".bak-v062b1",
     '    "click_text_in_window": ("high", "input", False),',
     '    "click_text_in_window": ("normal", "window", False),',
     "tests.test_v062_click_text", "B1 风险档从 high 降到 normal"),
    # B2: schema 偷偷加 x 坐标（模型可猜坐标）→ schema 判据红
    ("app/capabilities.py", ".bak-v062b2",
     '            "expect_text": {"type": "string", "minLength": 1, "maxLength": 80},\n        },\n        ["title", "text"],',
     '            "expect_text": {"type": "string", "minLength": 1, "maxLength": 80},\n            "x": {"type": "integer"},\n        },\n        ["title", "text"],',
     "tests.test_v062_click_text", "B2 schema 加回 x 坐标"),
    # B3: 权限闸失明（不再吃 allow_mouse_click）→ 闸门测试红
    ("app/capabilities.py", ".bak-v062b3",
     '            "click_text_in_window": self.allow_mouse_click,',
     '            "click_text_in_window": True,',
     "tests.test_v062_click_text", "B3 权限闸失明"),
    # D1: 危险词拒绝被去掉（点「发送」也放行）→ 危险词判据红
    ("app/ui_actions.py", ".bak-v062d1",
     '    if _looks_dangerous(name):\n        raise ValueError(',
     '    if False:\n        raise ValueError(',
     "tests.test_v062_click_text", "D1 危险词拒绝被绕过"),
    # V1: 强核对改成永远 False → 核对三档判据红
    ("app/ui_actions.py", ".bak-v062v1",
     '        return True, f"点后画面出现「{expect}」，核对通过"',
     '        return False, f"点后画面出现「{expect}」，但如实报未确认"',
     "tests.test_v062_click_text", "V1 强核对恒为未确认"),
    # V2: 无变化也报 partial（淡化未确认）→ 核对判据红
    ("app/ui_actions.py", ".bak-v062v2",
     '    return False, "点后画面没有变化，未确认效果（可能没点上，也可能点了但无可见反馈）"',
     '    return "partial", "点后画面没有变化，但算作部分确认"',
     "tests.test_v062_click_text", "V2 无变化报成部分确认"),
    # A1: 动作从 UI 集合移除（绕过 ui_mode=off 闸）→ 注册判据红
    ("app/capabilities.py", ".bak-v062a1",
     '"search_chat_conversation", "click_text_in_window",',
     '"search_chat_conversation",',
     "tests.test_v062_click_text", "A1 移出 UI 动作集合"),
]


def run(target):
    # 用文件路径 + 禁 cache：模块名方式下 pyc 的 mtime 秒级精度会让变异/还原之间
    # 命中同一份旧字节码，造成"还原后仍红"的假失败（v062 首跑踩过）。
    test_file = target.replace(".", "/") + ".py"
    r = subprocess.run(
        [PY, "-m", "pytest", test_file, "-q", "-p", "no:cacheprovider"],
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
