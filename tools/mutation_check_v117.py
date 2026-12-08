# -*- coding: utf-8 -*-
"""v1.0.17 变异验证：把三项 coverage 采集改坏，判据必须红。

纪律（踩过的坑）：
- 锚必须带行首缩进，且 assert 命中次数恰为 1（2 次命中比 0 次更危险）。
- 还原一律**直接写回原文 + 字节级核对**，不用「反向 replace」推期望值
  （new 含 old 子串时会失真，v1.0.14 因此误报 6 次「还原不干净」）。
- 变异自己语法错 = 不算数（v1.0.15 M2 教训），锚必须覆盖完整语句。
- 绝不用 git restore（会冲掉未提交改动）。
"""
import ast
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
TARGETS = ["tests/test_coverage_v117.py"]

MUTATIONS = [
    {
        "id": "M1",
        "desc": "探测失败也标 tested（测不到 ≠ 已测）",
        "file": "app/maintenance_health.py",
        "old": '    return "tested" if reach.get("available") else "test_failed"\n',
        "new": '    return "tested"\n',
    },
    {
        "id": "M2",
        "desc": "文件索引没采到也标 status_read（谎称已查）",
        "file": "app/maintenance_health.py",
        "old": '    return "status_read" if isinstance(signals.get("file_index"), dict) else "not_inspected"\n',
        "new": '    return "status_read"\n',
    },
    {
        "id": "M3",
        "desc": "回收站没采到也标 sized_only（谎称已扫）",
        "file": "app/maintenance_health.py",
        "old": '    return "sized_only" if _has_attribution(signals) else "not_inspected"\n',
        "new": '    return "sized_only"\n',
    },
    {
        "id": "M4",
        "desc": "可达性不可用时仍报 reachable（编造结论）",
        "file": "app/maintenance_health.py",
        "old": '        "reachable": bool(raw.get("reachable")) if available else False,\n',
        "new": '        "reachable": bool(raw.get("reachable")),\n',
    },
    {
        "id": "M5",
        "desc": "回收站统计武装清理清单（违反只读铁律）",
        "file": "app/environment.py",
        "old": '        "armed_cleanup": False,\n'
               '        "size_gb": round(total / (1024 ** 3), 2) if not errors or drives else None,\n',
        "new": '        "armed_cleanup": True,\n'
               '        "size_gb": round(total / (1024 ** 3), 2) if not errors or drives else None,\n',
    },
    {
        "id": "M6",
        "desc": "可达性探测抛异常不降级（会拖垮体检）",
        "file": "app/environment.py",
        "old": '    except Exception as exc:  # 超时/解析失败/无 socket 一律降级，绝不抛出去\n'
               '        return {\n'
               '            "available": False,\n'
               '            "domain": domain,\n'
               '            "reachable": False,\n'
               '            "reason": "探测未完成：" + type(exc).__name__,\n'
               '        }\n',
        "new": '    except Exception as exc:  # 超时/解析失败/无 socket 一律降级，绝不抛出去\n'
               '        raise\n',
    },
    {
        "id": "M7",
        "desc": "体检触发建索引扫描（违反只读）",
        "file": "app/maintenance_health.py",
        "old": '    index = file_index_module.FileIndex()\n'
               '    try:\n'
               '        return index.status()\n',
        "new": '    index = file_index_module.FileIndex()\n'
               '    try:\n'
               '        index.index_roots()\n'
               '        return index.status()\n',
    },
    {
        "id": "M8",
        "desc": "回收站报成已清空（谎称释放空间）",
        "file": "app/maintenance_health.py",
        "old": '        "emptied": False,\n    }\n',
        "new": '        "emptied": True,\n    }\n',
    },
]


def syntax_ok(path):
    try:
        ast.parse(path.read_text(encoding="utf-8"))
        return True
    except SyntaxError:
        return False


def run_tests():
    result = subprocess.run(
        [sys.executable, "-m", "pytest", *TARGETS, "-q", "--no-header"],
        cwd=str(ROOT), capture_output=True, text=True)
    return result.returncode, (result.stdout or "") + (result.stderr or "")


def main():
    baseline_rc, _ = run_tests()
    print("基线 returncode=%d（应为 0）" % baseline_rc)
    if baseline_rc != 0:
        print("基线不绿，变异无意义，先修判据")
        return 1

    caught, missed, invalid = 0, [], []
    for mut in MUTATIONS:
        path = ROOT / mut["file"]
        original = path.read_text(encoding="utf-8")
        hits = original.count(mut["old"])
        if hits != 1:
            print("[%s] 锚命中 %d 次（必须恰为 1）→ 不算数" % (mut["id"], hits))
            invalid.append(mut["id"])
            continue
        path.write_text(original.replace(mut["old"], mut["new"], 1), encoding="utf-8")
        try:
            if not syntax_ok(path):
                print("[%s] 变异后语法坏 → 不算数（锚没覆盖完整语句）" % mut["id"])
                invalid.append(mut["id"])
                continue
            rc, out = run_tests()
            if rc != 0:
                reds = [line for line in out.splitlines() if "FAILED" in line]
                print("[%s] 抓住 ✓ 红 %d 条 — %s" % (mut["id"], len(reds), mut["desc"]))
                caught += 1
            else:
                print("[%s] 漏网 ✗ — %s" % (mut["id"], mut["desc"]))
                missed.append(mut["id"])
        finally:
            path.write_text(original, encoding="utf-8")
            if path.read_text(encoding="utf-8") != original:
                print("[%s] 还原不一致，已强制写回原文" % mut["id"])
            if not syntax_ok(path):
                print("[%s] 还原后语法坏！" % mut["id"])

    print()
    print("变异被抓 %d/%d" % (caught, len(MUTATIONS)))
    if missed:
        print("漏网: %s" % ", ".join(missed))
    if invalid:
        print("不算数（锚问题）: %s" % ", ".join(invalid))

    final_rc, _ = run_tests()
    print("还原后基线 returncode=%d（应为 0）" % final_rc)
    for mut in MUTATIONS:
        if not syntax_ok(ROOT / mut["file"]):
            print("源文件语法坏: %s" % mut["file"])
            return 1
    print("源文件语法全部 OK")
    return 0 if not missed and not invalid and final_rc == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
