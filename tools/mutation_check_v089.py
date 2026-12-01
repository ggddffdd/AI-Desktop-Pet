"""v0.89.0 变异校验：外部工具进计划的提示词判据，改坏必红。

铁律：真实改源码 → 跑测试 → 原文精确定位还原（不用 git restore）。
覆盖两条防回归线：
- 外部工具能进计划 / 两个以上先 propose_plan / 计划批准不免除逐项确认
- 单个只读外部工具仍可直接调用（不能矫枉过正）
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
PROMPTS = os.path.join(ROOT, "app", "brain", "prompts.py")
# 这个仓库的 tests/ 没有 __init__.py，unittest Method 级点分路径解析不到，
# 但整个模块名可用（实测 `python -m unittest tests.test_prompt` OK）。跑整模块。
TESTS = ["tests.test_prompt"]


def read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def run_tests():
    proc = subprocess.run(
        [PY, "-m", "unittest"] + TESTS,
        cwd=ROOT, capture_output=True, text=True, timeout=120,
    )
    tail = (proc.stdout + proc.stderr).strip().splitlines()[-1:] or [""]
    return proc.returncode == 0, tail[0]


MUTATIONS = [
    # 1. 删掉「外部工具进计划铁律」整段 → 退回 v0.88 老路：模型散着调 MCP，
    #    4 轮真机对话一次 journal 都没生成。
    ("1 删外部工具进计划铁律", PROMPTS,
     "    \"外部工具进计划铁律（v0.89.0）：mcp__ 工具也是电脑操作，但**是否进计划只看有无副作用**：\"\n"
     "    \"两个或以上的有副作用动作（写文件/建目录/删除/点按钮填入/外部工具写调用等，无论内置还是 \"\n"
     "    \"mcp__ 外部工具）必须先 propose_plan 汇总成一份计划再执行，不要一轮一个散着调、让用户连点\"\n"
     "    \"好几次确认框、崩溃后又无法续跑；纯只读调用（列出目录/读文件/查状态，含只读 mcp__ 工具）\"\n"
     "    \"按既有规则直接调用，不需要放进计划。\"\n"
     "    \"计划批准不免除高风险逐项确认——外部工具在计划里仍会逐个弹框，安全闸门一条不放宽。\"\n",
     ""),
    # 2. 把「必须先 propose_plan」改成「直接调用」→ 模型继续散着调。
    ("2 多步外部工具不必先做计划", PROMPTS,
     "必须先 propose_plan 汇总成",
     "可直接逐项调用"),
    # 3. 删掉「计划批准不免除逐项确认」→ 暗示一次批准可覆盖高风险，是安全闸门回退。
    ("3 计划免除逐项确认", PROMPTS,
     "计划批准不免除高风险逐项确认",
     "计划批准可覆盖高风险逐项确认"),
    # 4. 删掉 L866 里「外部工具不是计划盲区」→ 模型仍认为计划只含内置动作。
    ("4 外部工具仍是计划盲区", PROMPTS,
     "外部工具不是计划盲区，多步 MCP 任务必须进计划，否则崩溃后无法续跑",
     "计划仅含内置动作"),
    # 5. 删掉「单个只读外部工具可直接调用」→ 矫枉过正，一步活也要弹计划框。
    ("5 纯只读调用也要做计划", PROMPTS,
     "按既有规则直接调用，不需要放进计划",
     "也必须先进计划再执行"),
]


def main():
    print("=" * 66)
    print("v0.89.0 变异校验（全红才是好测试）")
    print("=" * 66)
    ok_all = True
    for name, path, old, new in MUTATIONS:
        original = read(path)
        if old not in original:
            print(f"[SKIP] {name}：原文定位失败，需人工核对")
            ok_all = False
            continue
        if original.count(old) != 1:
            print(f"[SKIP] {name}：原文出现 {original.count(old)} 次，不唯一")
            ok_all = False
            continue
        write(path, original.replace(old, new, 1))
        try:
            passed, tail = run_tests()
        finally:
            write(path, original)          # 精确还原原文
        status = "红(期望)" if not passed else "绿(预期红!)"
        print(f"[{status}] {name} :: {tail}")
        if passed:
            ok_all = False
    print("=" * 66)
    passed, tail = run_tests()
    print(f"[还原后] {'绿' if passed else '红!'} :: {tail}")
    print("=" * 66)
    print("结论：" + ("全部变异都能被抓住，测试有效" if ok_all and passed
                     else "有变异没被抓住或还原不干净，需修判据"))
    return 0 if (ok_all and passed) else 1


if __name__ == "__main__":
    sys.exit(main())
