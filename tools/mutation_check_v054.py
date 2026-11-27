# -*- coding: utf-8 -*-
"""v0.54.0 变异必红：network_diagnose 网络诊断只读工具。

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
TEST = "tests.test_network_diag"

# (变异文件, 备份后缀, 旧串, 新串, 说明)
MUTATIONS = [
    # A1: 平均延迟解析失效（无 fallback，avg_rtt_ms 会变 None）→ 解析测试红
    ("app/network_diag.py", ".bak-v054a1",
     '_RE_PING_AVG = re.compile(r"(?:平均|Average)\\s*=\\s*(\\d+)\\s*ms", re.I)',
     '_RE_PING_AVG = re.compile(r"NEVER_MATCH_XYZ", re.I)',
     "A1 ping 平均延迟解析失效"),
    # A2: 默认网关解析失效 → 网关测试红
    ("app/network_diag.py", ".bak-v054a2",
     '    match = _RE_GATEWAY.search(body)',
     '    match = None',
     "A2 默认网关解析失效"),
    # A3: 丢弃监听筛选 → 端口测试红（把 ESTABLISHED 也算进来）
    ("app/network_diag.py", ".bak-v054a3",
     '        if "LISTEN" not in status.upper():\n            continue',
     '        if False:\n            continue',
     "A3 端口 LISTEN 筛选失效"),
    # A4: validate_checks 白名单校验短路 → 任意主机项能过 → 校验测试红
    ("app/network_diag.py", ".bak-v054a4",
     '        if not isinstance(item, str) or item not in VALID_CHECKS:\n            raise ValueError("不支持的诊断项目，只支持：%s" % ", ".join(VALID_CHECKS))',
     '        if False:\n            raise ValueError("不支持的诊断项目")',
     "A4 检查项白名单校验失效"),
    # A5: 真 ping 失败不再降级而是冒异常 → 降级测试红
    ("app/network_diag.py", ".bak-v054a5",
     '        return {"target": target, "available": False,\n                "reason": "ping 无法执行：" + type(exc).__name__}',
     '        raise',
     "A5 ping 失败不降级"),
    # A6: 工具不注册进只读清单 → 注册测试红
    ("app/ai_client.py", ".bak-v054a6",
     '    "network_diagnose": "网络诊断",',
     '    "network_diagnose_REMOVED": "网络诊断",',
     "A6 诊断工具中文标签丢失"),
    # A7: 分发不调用 diagnose → 分发测试红
    ("app/ai_client.py", ".bak-v054a7",
     '        return network_diag.diagnose(arguments.get("checks"))',
     '        return {"checks": [], "evidence": []}',
     "A7 分发不调用诊断编排"),
    # B1: 工具数快照 70→71 靠改源码工具？这里改测试无效，改为改 spec 的 name 触发重复检测
    ("app/ai_client.py", ".bak-v054b1",
     '            "name": "network_diagnose",',
     '            "name": "network_diagnose_dup",',
     "B1 工具 spec 名称被改坏"),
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
