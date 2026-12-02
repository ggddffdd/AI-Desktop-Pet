"""v0.98.0 变异校验：短承接词锚定，改坏必红。

铁律：真实改源码 → 跑对应测试 → 原文精确定位还原（不用 git restore、不用备份覆盖）。
还原判据用源码逐字节比对（沿用 v0.92 修好的方式），与测试环境无关。

覆盖：
- 把 system prompt 里的真实名占位改回去 → "prompt 无真实 Agent 名"判据必须红
- 前面的锚定提取改回首句 → "锚定取末尾问句"判据必须红
- 短承接词识别恒 False → 短承接词识别判据必须红
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
PROMPTS = os.path.join(ROOT, "app", "brain", "prompts.py")
INTENT = os.path.join(ROOT, "app", "intent.py")
TEST = "tests/test_v098_short_ack.py"


def read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def run_tests(spec):
    proc = subprocess.run(
        [PY, "-m", "pytest"] + spec.split() + ["-q", "--no-header", "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True, timeout=300,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
    )
    tail = (proc.stdout + proc.stderr).strip().splitlines()[-1:] or [""]
    return proc.returncode == 0, tail[0]


MUTATIONS = [
    # 1. system prompt 重新塞回真实 Agent 名 → 头号根因复现
    ("1 prompt 重新硬编码真实名", PROMPTS,
     '"某GUI助手文 → 某GUI助手玩). Near matches are hints ONLY — list them for the user to "',
     '"小臭文AI → 小臭玩AI). Near matches are hints ONLY — list them for the user to "'),
    # 2. 锚定提取退回取首句 → 14 项自启目标丢失
    ("2 锚定改回取首句", INTENT,
     '        anchor = questions[-1] if questions else (sentences[-1] if sentences else content)',
     '        anchor = sentences[0] if sentences else content'),
    # 3. 短承接词识别恒 False → 所有"查/好/嗯"不受保护
    ("3 短承接词识别恒假", INTENT,
     '    return cleaned in SHORT_ACKS or len(cleaned) <= 1',
     '    return False'),
]


def verify_restored(originals):
    return [path for path, text in originals.items() if read(path) != text]


def main():
    print("=" * 68)
    print("v0.98.0 变异校验（全红才是好测试）")
    print("=" * 68)
    ok_all = True
    originals = {}
    for _name, path, _old, _new in MUTATIONS:
        if path not in originals:
            originals[path] = read(path)
    for name, path, old, new in MUTATIONS:
        original = originals[path]
        if original.count(old) != 1:
            print(f"[SKIP] {name}：原文定位失败/不唯一（{original.count(old)} 次）")
            ok_all = False
            continue
        write(path, original.replace(old, new, 1))
        try:
            passed, tail = run_tests(TEST)
        finally:
            write(path, original)
        status = "红(期望)" if not passed else "绿(预期红!)"
        print(f"[{status}] {name} :: {tail}")
        if passed:
            ok_all = False
    print("=" * 68)
    dirty = verify_restored(originals)
    if dirty:
        print("[还原后] 不干净：" + ", ".join(dirty))
        ok_all = False
    else:
        print(f"[还原后] 干净（{len(originals)} 个目标文件逐字节一致）")
    print("=" * 68)
    print("结论：" + ("全部变异都能被抓住，源码已完整还原" if ok_all
                     else "有变异没被抓住或源码还原不干净，需修判据"))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
