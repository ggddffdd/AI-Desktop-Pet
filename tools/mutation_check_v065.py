# -*- coding: utf-8 -*-
"""v0.65.0 变异必红：蓝屏/转储只读报告。

用完即删。每条变异：改源码 → 目标测试必须红 → 还原 → 断言还原后全绿。
覆盖：bugcheck 码原样带回、bugcheck 事件解析、转储清单、独立降级、隐私字段。
"""
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mutation_locate import resolve_mutation_path  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

MUTATIONS = [
    # B1: bugcheck 码写死（不原样带回）→ 判据红
    ("app/environment.py", ".bak-v065b1",
     '        item["bugcheck_code"] = code or None',
     '        item["bugcheck_code"] = "0x00000000"',
     "tests.test_v065_blue_screen", "B1 bugcheck 码写死、不原样带回"),
    # P1: 参数列表写死（不原样带回）→ 判据红
    ("app/environment.py", ".bak-v065p1",
     '        item["bugcheck_parameters"] = [p for p in params if p] or None',
     '        item["bugcheck_parameters"] = ["0x0"]',
     "tests.test_v065_blue_screen", "P1 bugcheck 参数写死"),
    # V1: 事件时间丢弃 → 判据红
    ("app/environment.py", ".bak-v065v1",
     '    item = {"event_id": event_id, "time": _attr_time()}',
     '    item = {"event_id": event_id, "time": None}',
     "tests.test_v065_blue_screen", "V1 事件时间被丢弃"),
    # D1: 两源都失败仍标可用（伪造结论）→ 判据红
    ("app/environment.py", ".bak-v065d1",
     '    result["unavailable"] = not (result["dump_available"] or result["events_available"])',
     '    result["unavailable"] = False',
     "tests.test_v065_blue_screen", "D1 两源失败仍标可用"),
    # D2: 转储清单失败不记 error（掩盖失败）→ 判据红
    ("app/environment.py", ".bak-v065d2",
     '        result["errors"].append(f"dump: {type(exc).__name__}: {exc}")',
     '        pass',
     "tests.test_v065_blue_screen", "D2 转储失败被掩盖"),
    # D3: 转储清单缺失 MEMORY.DMP 也记错误（误报）→ 判据红
    ("app/environment.py", ".bak-v065d3",
     '    except Exception:\n        pass  # MEMORY.DMP 不存在是常态，不算错误',
     '    except Exception as exc:\n        errors.append("memory: " + type(exc).__name__)',
     "tests.test_v065_blue_screen", "D3 MEMORY.DMP 缺失被误报为错误"),
    # N1: 提示词指引丢失（不声明「不解析内容/不猜根因」）→ 判据红
    ("app/brain/prompts.py", ".bak-v065n1",
     '        "bugcheck 码/参数原样带回、不翻译含义、不猜根因。查不到事件不代表没蓝过屏"',
     '        "bugcheck 码/参数可自行解读根因。查不到事件不代表没蓝过屏"',
     "tests.test_v065_blue_screen", "N1 提示词不再声明不猜根因"),
    # R1: 工具标签被改坏 → 判据红
    ("app/brain/prompts.py", ".bak-v065r1",
     '    "analyze_blue_screen": "分析蓝屏记录",',
     '    "analyze_blue_screen": "（已移除）",',
     "tests.test_v065_blue_screen", "R1 工具标签被改坏"),
]


def run(target):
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
