# -*- coding: utf-8 -*-
"""v0.63.0 变异必红：电源计划管理（只读报告 + 提权切换）。

用完即删。每条变异：改源码 → 目标测试必须红 → 还原 → 断言还原后全绿。
覆盖：GUID 白名单、语义关键词映射、风险档、权限闸、执行回读核对、解析降级。
"""
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mutation_locate import resolve_mutation_path  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

# (变异文件, 备份后缀, 旧串, 新串, 必红测试, 说明)
MUTATIONS = [
    # B1: 风险档 high→normal（去掉逐项确认/auto 不豁免）→ 判据红
    ("app/capabilities.py", ".bak-v063b1",
     '    "set_power_plan": ("high", "system", False),',
     '    "set_power_plan": ("normal", "system", False),',
     "tests.test_v063_power_plan", "B1 风险档从 high 降到 normal"),
    # G1: GUID 校验去掉白名单约束（任意 GUID 都放行）→ 判据红
    ("app/elevation.py", ".bak-v063g1",
     '    return bool(_POWER_GUID_RE.match(normalized) and normalized in _BUILTIN_POWER_GUIDS)',
     '    return bool(_POWER_GUID_RE.match(normalized))',
     "tests.test_v063_power_plan", "G1 GUID 白名单被去掉（任意 GUID 放行）"),
    # G2: 参数化提权任务被移除（调用方传不进命令但任务不存在了）→ job_command 判据红
    ("app/elevation.py", ".bak-v063g2",
     '    "set_power_plan": (\n        ("powercfg", "/setactive", PARAM_TOKEN),\n    ),',
     '    "set_power_plan": (\n        ("powercfg", "/setactive", "BALANCED"),\n    ),',
     "tests.test_v063_power_plan", "G2 命令模板不再用参数占位符"),
    # K1: 关键词映射把 high 指到节能（错误映射）→ 判据红
    ("app/maintenance.py", ".bak-v063k1",
     '    "high": ("8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c", "高性能 / High performance"),',
     '    "high": ("a1841308-3541-4fab-bc81-f71556f20b4a", "高性能 / High performance"),',
     "tests.test_v063_power_plan", "K1 high 关键词错映射到节能 GUID"),
    # V1: 执行回读核对恒报失败（嘴炮未确认，功能劣化）→ 判据红
    ("app/maintenance.py", ".bak-v063v1",
     '    if active and str(active.get("guid", "")).lower() == value:',
     '    if False:',
     "tests.test_v063_power_plan", "V1 回读核对恒报未确认"),
    # D1: 只读报告把「查不到」标成可用（伪造结论）→ 判据红
    ("app/environment.py", ".bak-v063d1",
     '    result["unavailable"] = all(result[k] is None for k, _, _ in commands)',
     '    result["unavailable"] = False',
     "tests.test_v063_power_plan", "D1 全失败仍标成可用"),
    # P1: 权限闸不认 allow_set_power_plan（绕过开关）→ 判据红
    ("app/capabilities.py", ".bak-v063p1",
     '        if name == "set_power_plan" and not self.allow_set_power_plan:',
     '        if False:',
     "tests.test_v063_power_plan", "P1 权限闸被绕过"),
    # R1: 只读工具 schema 从提示词消失（模型看不到）→ 标签判据红
    ("app/brain/prompts.py", ".bak-v063r1",
     '    "get_power_plan_report": "查看当前电源计划",',
     '    "get_power_plan_report": "（已移除）",',
     "tests.test_v063_power_plan", "R1 只读工具标签被改坏"),
]


def run(target):
    # 文件路径 + 禁 cache：模块名方式下 pyc 的 mtime 秒级精度会造成
    # "还原后仍红"的假失败（v062 首跑踩过，v063 沿用对策）。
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
