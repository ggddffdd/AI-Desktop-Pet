# -*- coding: utf-8 -*-
"""v0.53.0 变异必红：B9 危险程序名单 + B10 确认内容预览。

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
TEST = "tests.test_v053_safety"

# (变异文件, 备份后缀, 旧串, 新串, 说明)
MUTATIONS = [
    # A1: 危险名单判定短路（精确名单失效）→ 名字黑名单测试红
    ("app/app_discovery.py", ".bak-v053a1",
     '        if _normalize(shown) in _DANGEROUS_EXACT:',
     '        if False:',
     "A1 危险程序精确名单失效"),
    # A2: token 判定短路（PowerShell Pro / Python IDE 这类变体放过来）→ 测试红
    ("app/app_discovery.py", ".bak-v053a2",
     '    if any(token in lower for token in _DANGEROUS_LONG_TOKENS):\n        return True',
     '    if False:\n        return True',
     "A2 危险 token 判定失效"),
    # A3: find_app 入口不拒绝，先搜系统路径 → 拦截测试红
    ("app/app_discovery.py", ".bak-v053a3",
     '    if is_dangerous_app(name):\n        _reject(name)  # 先拒绝，不搜系统路径、不进缓存',
     '    if False:\n        _reject(name)',
     "A3 发现层入口拦截失效"),
    # A4: 解析结果复核失效 → 指向 cmd 的快捷方式放行 → 测试红
    ("app/app_discovery.py", ".bak-v053a4",
     '    if hit is not None and is_dangerous_app(name, hit[1] if len(hit) > 1 else None):',
     '    if False:',
     "A4 启动目标复核失效"),
    # A5-A7: 三个打开动作任一退出高风险清单 → 快照/清单测试红
    ("app/capabilities.py", ".bak-v053a5",
     '    "open_app": ("high", "app", False),',
     '    "open_app": ("normal", "app", False),',
     "A5 open_app 退出高风险清单"),
    ("app/capabilities.py", ".bak-v053a6",
     '    "open_website": ("high", "web", False),',
     '    "open_website": ("normal", "web", False),',
     "A6 open_website 退出高风险清单"),
    ("app/capabilities.py", ".bak-v053a7",
     '    "open_settings": ("high", "settings", False),',
     '    "open_settings": ("normal", "settings", False),',
     "A7 open_settings 退出高风险清单"),
    # B1: validate 不接内容预览 → 所有确认文案测试红
    ("app/capabilities.py", ".bak-v053b1",
     '''        return confirm_detail.augment_label(
            name, _url_aware_label(name, label, value), value
        ), value''',
     '        return _url_aware_label(name, label, value), value',
     "B1 validate 确认文案丢内容"),
    # B2: revalidate 不接内容预览 → 复核后文案测试红
    ("app/capabilities.py", ".bak-v053b2",
     '''        return confirm_detail.augment_label(
            name, _url_aware_label(name, label, current), current
        ), current''',
     '        return _url_aware_label(name, label, current), current',
     "B2 revalidate 确认文案丢内容"),
    # B3: 文件写入映射被改坏 → 覆盖测试红
    ("app/confirm_detail.py", ".bak-v053b3",
     '    "append_text_file": "content",',
     '    "append_text_file_x": "content",',
     "B3 追加文件预览映射失效"),
    # B4: token 脱敏被去掉 → 脱敏测试红
    ("app/confirm_detail.py", ".bak-v053b4",
     '    text = _TOKEN_RE.sub(lambda match: match.group(1) + "-****(已脱敏)", text)',
     '    text = text',
     "B4 确认文案泄露 token"),
    # B5: 派单动作映射清空 → 派单任务预览测试红
    ("app/confirm_detail.py", ".bak-v053b5",
     '_DELEGATE_ACTIONS = frozenset({"delegate_cli", "delegate_gui"})',
     '_DELEGATE_ACTIONS = frozenset()',
     "B5 派单任务预览失效"),
]


def run(module):
    result = subprocess.run(
        [PY, "-m", "unittest", module],
        cwd=ROOT, capture_output=True, text=True, timeout=600,
    )
    return result.returncode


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
        for item in failures:
            print(" -", item)
        sys.exit(1)
    print(f"=== 变异检查全部通过：{len(MUTATIONS)}/{len(MUTATIONS)} 全红全绿 ===")


if __name__ == "__main__":
    main()
