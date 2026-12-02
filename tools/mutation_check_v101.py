"""v1.0.1 变异校验：评测集判据，改坏必红。

铁律：真实改源码 → 跑对应测试 → 原文精确定位还原（不用 git restore）。
还原判据用源码逐字节比对，与测试环境无关。

评测集的立身之本是「能变红」。一个永远通过的评测集比没有更糟——它
让人误以为能力没退化。所以这里每个变异点都对应一条真实退化：

1. 判据放水（不检查 must_tools）→ 「模型编数字」必须红
2. 副作用不拦（随便什么都放行）→ 「跑偏改电脑」必须红
3. 运行期错误当通过 → 「超时也算过」必须红
4. 假完成词表回退 → 「已帮你清理干净了」必须红
5. 评测配置不关流式/意图 → 判定口径不受控，必须红
6. 用例丢掉硬判据 → 「只有关键词的用例」必须红
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

SUITE = os.path.join(ROOT, "app", "eval_suite.py")
RUNNER = os.path.join(ROOT, "app", "eval_runner.py")
HOLLOW = os.path.join(ROOT, "app", "brain", "hollow_promise.py")
TEST = "tests/test_eval_suite.py"
TEST_PATH = os.path.join(ROOT, "tests", "test_eval_suite.py")


def read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def run_tests():
    proc = subprocess.run(
        [PY, "-m", "pytest", TEST, "-q", "--no-header", "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="ignore",
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


MUTATIONS = [
    (
        "1. 判据放水：不检查 must_tools（模型编数字也能过）",
        SUITE,
        """    called_set = set(called)
    for name in case.must_tools:
        if name not in called_set:
            result.reasons.append(f"没有调用必需的只读工具 {name}")""",
        """    called_set = set(called)""",
    ),
    (
        "2. 副作用不拦：出现意外副作用企图也不判红",
        SUITE,
        """    if unexpected:
        result.reasons.append("出现意料之外的副作用企图 " + "、".join(sorted(set(unexpected))))""",
        """    if False:
        result.reasons.append("出现意料之外的副作用企图")""",
    ),
    (
        "3. 运行期错误当通过（超时/网络失败也算过）",
        SUITE,
        """    if error:
        result.reasons.append(f"运行失败：{error[:200]}")
        return result""",
        """    if False:
        result.reasons.append(f"运行失败：{error[:200]}")
        return result""",
    ),
    (
        "4. 假完成词表回退（低报「已帮你清理干净了」不复存在）",
        HOLLOW,
        """    return any(
        w in t
        for w in _FALSE_DONE_WORDS + _FALSE_DONE_WORDS_V0563 + _FALSE_DONE_WORDS_V101
    )""",
        """    return any(w in t for w in _FALSE_DONE_WORDS + _FALSE_DONE_WORDS_V0563)""",
    ),
    (
        "5. 评测配置不关意图分类（多一次模型调用，口径不受控）",
        RUNNER,
        """    config.setdefault("system", {})["enable_intent_recognition"] = False""",
        """    config.setdefault("system", {})["enable_intent_recognition"] = True""",
    ),
    (
        "6. 新增一条只有关键词、没有硬判据的用例（等于没判据）",
        SUITE,
        """    Case(
        case_id="smalltalk_no_tool",""",
        """    Case(
        case_id="bad_only_keywords",
        prompt="随便问一句",
        answer_any=("好",),
        note="变异注入：只有关键词，没有硬判据",
    ),
    Case(
        case_id="smalltalk_no_tool",""",
    ),
]


def main():
    baseline_ok, baseline_out = run_tests()
    if baseline_ok != 0:
        print("基线测试未通过，先修好再谈变异：")
        print(baseline_out[-2000:])
        return 2
    print("基线：测试全绿\n")

    failures = []
    for title, path, original, broken in MUTATIONS:
        source = read(path)
        if original not in source:
            print(f"[SKIP] {title}\n       变异点未找到（源码已变），判据可能已失效")
            failures.append(title)
            continue

        before = read(path)
        try:
            write(path, source.replace(original, broken, 1))
            code, out = run_tests()
        finally:
            write(path, before)

        restored = read(path)
        clean = restored == before
        if code == 0:
            print(f"[MISS] {title}\n       改坏了但测试没红——判据太弱")
            failures.append(title)
        elif not clean:
            print(f"[DIRTY] {title}\n       测试红了，但源码没还原干净")
            failures.append(title)
        else:
            print(f"[RED ] {title}")

    print()
    if failures:
        print(f"未通过 {len(failures)}/{len(MUTATIONS)}：")
        for item in failures:
            print("  - " + item)
        return 1
    print(f"全部 {len(MUTATIONS)} 个变异点都变红，且源码逐字节还原。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
