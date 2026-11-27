# -*- coding: utf-8 -*-
"""v0.50.1 变异必红：嘴炮词表补漏 + 受管 Edge 开关回权限页。

用完即删。每条变异：改源码 → 目标测试必须红 → 还原 → 断言还原后全绿。
"""
import shutil
import subprocess
import sys

sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parent))
from _mutation_locate import resolve_mutation_path  # noqa: E402
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

TESTS = [
    "tests.test_hollow_promise",
    "tests.test_settings",
    "tests.test_brain_only_ui",
]


def run(module):
    r = subprocess.run(
        [PY, "-m", "unittest"] + module,
        cwd=ROOT, capture_output=True, text=True, timeout=600,
    )
    return r.returncode


# (变异文件, 备份后缀, 旧串, 新串, 必红测试, 说明)
MUTATIONS = [
    # A1: 承诺词「先开」删掉 → 实录 #437 漏判 → 回归锁红
    ("app/ai_client.py", ".bak-ag1", '"先开", "先打开", "先启动", "先运行", "先导航",\n    ',
     '', "tests.test_hollow_promise", "A1 删承诺词「先开」组"),
    # A2: 承诺词「好，打开」删掉 → 实录 #427「好，打开你默认的浏览器。」漏判
    ("app/ai_client.py", ".bak-ag2", '"好，打开", "好，启动", "好，运行", "好，执行",',
     '"好，启动", "好，运行", "好，执行",', "tests.test_hollow_promise", "A2 删承诺词「好，打开」"),
    # A3: 动作词「导航」删掉 → #437 无动作词命中漏判
    ("app/ai_client.py", ".bak-ag3", '    "导航", "开一个", "开个",\n',
     '', "tests.test_hollow_promise", "A3 删动作词「导航/开一个」组"),
    # B1: _save 不写 allow_browser → 接线测试红（保存值断言 False≠True）
    ("app/settings_panel.py", ".bak-bg1",
     '            "allow_browser": bool(self.allow_browser_check.isChecked()),\n',
     '', "tests.test_settings", "B1 _save 丢 allow_browser 写入"),
    # B2: _load 不读 allow_browser → 加载默认 False，勾选测试红
    ("app/settings_panel.py", ".bak-bg2",
     '''        self.allow_browser_check.setChecked(
            bool(permissions.get("allow_browser", False))
        )
''',
     '', "tests.test_settings", "B2 _load 丢 allow_browser 读取"),
    # B3: 控件整个不建 → test_settings 与 brain_only 双红
    ("app/settings_panel.py", ".bak-bg3",
     '        self.allow_browser_check = QCheckBox("允许打开网页与操作受管 Edge 窗口（仍需逐项确认）")\n',
     '        self.allow_browser_check = None  # MUTATED\n',
     "tests.test_settings", "B3 控件不创建"),
    # B4: 闸门不再吃 allow_browser（check_toggle 放行）→ 接线测试红
    ("app/capabilities.py", ".bak-bg4",
     '        if name in _BROWSER_ACTIONS and not self.allow_browser:\n',
     '        if name in _BROWSER_ACTIONS and False and not self.allow_browser:\n',
     "tests.test_settings", "B4 闸门 check_toggle 失明"),
    # B5: 闸门 check() 失明（另一处闸）
    ("app/capabilities.py", ".bak-bg5",
     '''        elif name in _BROWSER_ACTIONS:
            if not self.allow_browser:
''',
     '''        elif name in _BROWSER_ACTIONS:
            if False and not self.allow_browser:
''',
     "tests.test_settings", "B5 闸门 check() 失明"),
    # C1: 退休名单没更新（控件名加回退休表）→ brain_only 红
    ("tests/test_brain_only_ui.py", ".bak-cg1",
     '    # v0.50.1：allow_browser_check 已随受管 Edge 能力回归补回权限页，\n',
     '    "allow_browser_check",\n    # v0.50.1：allow_browser_check 已随受管 Edge 能力回归补回权限页，\n',
     "tests.test_brain_only_ui", "C1 判据回退（控件重进退休名单）"),
]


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
            rc = run([target])
            if rc == 0:
                failures.append(f"{label}: 变异后 {target} 仍全绿 → 假绿，判据失效！")
            else:
                print(f"[PASS] {label}: {target} 变红")
        finally:
            shutil.copy2(backup, path)
            backup.unlink(missing_ok=True)
        # 还原后必须回绿
        if run([target]) != 0:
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
