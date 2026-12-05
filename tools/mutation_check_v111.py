#!/usr/bin/env python
"""v1.0.11 变异检查：本机应用库 + 短词防误命中 + 候选提示 + 嘴炮新词表。

设计原则与 v107~v110 一致：
- 每条变异先在源文件定位唯一锚（带行首缩进），改坏 -> 跑指定测试 -> 断言变红
  -> 按原文反向替换还原 -> 断言还原后变绿。
- 绝不用 git restore（会冲掉未提交的其它改动），还原后逐字节核对。
- 任一步不符即 FAIL，不静默跳过。
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _pick_python():
    candidates = [
        os.environ.get("AI_DESKTOP_PET_PY"),
        r"C:\Users\xyb\AppData\Local\Programs\Python\Python312\python.exe",
        sys.executable,
    ]
    for exe in candidates:
        if not exe or not os.path.exists(exe):
            continue
        probe = subprocess.run([exe, "-c", "import pytest"], capture_output=True)
        if probe.returncode == 0:
            return exe
    return sys.executable


PY = _pick_python()
CATALOG = os.path.join(ROOT, "app", "app_catalog.py")
HOLLOW = os.path.join(ROOT, "app", "brain", "hollow_promise.py")
ACTIONS = os.path.join(ROOT, "app", "actions.py")
CATALOG_TEST = "tests/test_app_catalog.py"
HOLLOW_TEST = "tests/test_hollow_promise.py"


def read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def run_tests(target):
    proc = subprocess.run(
        [PY, "-m", "pytest", target, "-q", "--no-header", "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True,
    )
    out = (proc.stdout + proc.stderr).decode("utf-8", "replace")
    return proc.returncode, out


MUTATIONS = [
    (
        "M1 coze 别名整组删掉（真机 co/Coze.exe 又解析不到）",
        CATALOG,
        '    "扣子": ("扣子", "coze", "coze.exe", "co", "字节扣子", "coze ai"),\n',
        '    # 变异：删掉扣子别名组\n',
        CATALOG_TEST,
    ),
    (
        "M2 短 ASCII 精确复核关掉（co 又误命中 AgnesCode）",
        CATALOG,
        '    if _is_short_ascii(name):\n'
        '        return find(name) if _exact_only_exists(name, find) else None\n'
        '    return find(name)\n',
        '    # 变异：短词也走宽松匹配\n'
        '    return find(name)\n',
        CATALOG_TEST,
    ),
    (
        "M3 候选里不剥路径（本机路径泄进上下文）",
        CATALOG,
        '        text = os.path.basename(_strip_exe(value).strip())\n',
        '        text = _strip_exe(value).strip()  # 变异：不剥路径\n',
        CATALOG_TEST,
    ),
    (
        "M4 open_app 失败不再列候选（模型又得嘴炮）",
        ACTIONS,
        '        candidates = app_catalog.suggest_candidates(name)\n'
        '        hint = ("；本机相似应用：" + "、".join(candidates)) if candidates else ""\n',
        '        candidates = []\n'
        '        hint = ""  # 变异：不列候选\n',
        CATALOG_TEST,
    ),
    (
        "M5 嘴炮新词表加了但检测函数没用上（半接线）",
        HOLLOW,
        '        _HOLLOW_CLAIM_WORDS + _HOLLOW_CLAIM_WORDS_V1100 + _HOLLOW_CLAIM_WORDS_V1111\n',
        '        _HOLLOW_CLAIM_WORDS + _HOLLOW_CLAIM_WORDS_V1100\n',
        HOLLOW_TEST,
    ),
    (
        "M6 新词表整段清空（真机三句又全部漏网）",
        HOLLOW,
        '_HOLLOW_CLAIM_WORDS_V1111 = (\n'
        '    "现在补调", "这就补调", "马上补调", "补调打开", "补调工具",\n'
        '    "现在真正执行", "我现在真正", "这就真正执行",\n'
        '    "按你给的准确", "按你点名的准确", "准确应用名再试",\n'
        ')\n',
        '_HOLLOW_CLAIM_WORDS_V1111 = ()\n',
        HOLLOW_TEST,
    ),
]


def main():
    print("解释器：%s" % PY)
    results = []
    for name, path, old, new, target in MUTATIONS:
        text = read(path)
        hits = text.count(old)
        if hits != 1:
            print("[FAIL] %s：锚命中 %d 次（必须恰好 1 次），跳过即为不合格" % (name, hits))
            results.append(False)
            continue

        write(path, text.replace(old, new, 1))
        try:
            code, out = run_tests(target)
            red = code != 0
            print("[%s] %s" % ("红" if red else "绿(预期红!)", name))
            if not red:
                for line in out.strip().splitlines()[-6:]:
                    print("      | " + line)
            results.append(red)
        finally:
            restored = read(path).replace(new, old, 1)
            write(path, restored)
            if read(path) != text:
                print("[FAIL] %s：还原不干净！" % name)
                results.append(False)
                continue

        code, out = run_tests(target)
        if code != 0:
            print("[FAIL] %s：还原后仍然红（基线不绿）" % name)
            for line in out.strip().splitlines()[-6:]:
                print("      | " + line)
            results.append(False)
        else:
            print("     还原后绿 ✓")

    print()
    print("变异 %d/%d 精准全红且逐字节还原复绿" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
