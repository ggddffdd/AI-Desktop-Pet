#!/usr/bin/env python
"""v1.0.9 变异检查：审核报告 P2「MCP 超时状态」修复的判据体检。

设计原则与 v107/v108 一致：
- 每条变异先在源文件定位唯一锚（带行首缩进），改坏 -> 跑指定测试 -> 断言变红
  -> 按原文反向替换还原 -> 断言还原后变绿。
- 绝不用 git restore（会冲掉未提交的其它改动），还原后逐字节核对。
- 任一步不符即 FAIL，不静默跳过。

覆盖三条链路：
1. 超时文案（mcp_client）：thread / pool 两条路径都必须说清「请求可能已提交」；
2. 状态传递（action_result）：MCP 错误回执的 text / observation / note 三处；
3. 大哥拍板的安全规矩（mcp_bridge）：全部 high risk、undoable=False、verify=None，
   v1.0.9 只改文案与状态传递，不许顺手松绑。
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _pick_python():
    """挑一个装了 pytest 的解释器（沙箱默认 python 3.13 没有 pytest）。"""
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

MCP_CLIENT = os.path.join(ROOT, "app", "mcp_client.py")
ACTION_RESULT = os.path.join(ROOT, "app", "action_result.py")
MCP_BRIDGE = os.path.join(ROOT, "app", "mcp_bridge.py")

TEST_CLIENT = "tests/test_mcp_client.py"
TEST_RESULT = "tests/test_action_result.py"
TEST_PLAN = "tests/test_v089_mcp_plan.py"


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


# (名称, 文件, old, new, 测试目标)
MUTATIONS = [
    (
        "M1 统一超时文案改回旧含糊说法（不提可能已提交）",
        MCP_CLIENT,
        '            "请求可能已提交，远端仍可能完成；不要直接重试，先核对结果"\n',
        '            "远端调用失败"\n',
        TEST_CLIENT,
    ),
    (
        "M2 线程回退路径绕过统一文案",
        MCP_CLIENT,
        '    if t.is_alive():\n'
        '        return _timeout_result(timeout)\n',
        '    if t.is_alive():\n'
        '        return {"ok": False, "error": "MCP server 调用超时", "timeout": True}\n',
        TEST_CLIENT,
    ),
    (
        "M3 默认会话复用路径绕过统一文案",
        MCP_CLIENT,
        '        except Exception:\n'
        '            pass\n'
        '        return _timeout_result(timeout)\n',
        '        except Exception:\n'
        '            pass\n'
        '        return {"ok": False, "error": "MCP server 调用超时", "timeout": True}\n',
        TEST_CLIENT,
    ),
    (
        "M4 MCP 错误回执退回裸 JSON（用户只看到一串标点）",
        ACTION_RESULT,
        '            text = str(raw.get("error") or "")\n'
        '            observation = {',
        '            text = json.dumps(raw, ensure_ascii=False, default=repr)\n'
        '            observation = {',
        TEST_RESULT,
    ),
    (
        "M5 timeout 标志不进 observation（机器读不到结果未知）",
        ACTION_RESULT,
        '                k: raw[k] for k in ("ok", "timeout", "hint", "isError") if k in raw\n',
        '                k: raw[k] for k in ("ok", "hint", "isError") if k in raw\n',
        TEST_RESULT,
    ),
    (
        "M6 note 不补结果未知（只有人看到的文本有警告）",
        ACTION_RESULT,
        '                verification_note = (warning + verification_note).strip()\n',
        '                verification_note = verification_note\n',
        TEST_RESULT,
    ),
    (
        "M7 普通 MCP 错误也喊结果未知（没发起请求也吓人）",
        ACTION_RESULT,
        '            if raw.get("timeout") is True:\n'
        '                warning = (\n',
        '            if True:\n'
        '                warning = (\n',
        TEST_RESULT,
    ),
    (
        "M8 错误回执不限定 MCP 工具名（误伤派单等同名字段）",
        ACTION_RESULT,
        '        elif (str(name or "").startswith("mcp__")\n'
        '              and raw.get("ok") is False and "error" in raw):\n',
        '        elif (raw.get("ok") is False and "error" in raw):\n',
        TEST_RESULT,
    ),
    (
        "M9 松动大哥拍板的 MCP 安全规矩（risk 降级）",
        MCP_BRIDGE,
        '                risk="high",           # 全部逐项确认（大哥拍板），auto 档不豁免\n',
        '                risk="low",            # 全部逐项确认（大哥拍板），auto 档不豁免\n',
        TEST_PLAN,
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
    passed = sum(1 for r in results if r)
    print("变异 %d/%d 全部被抓住" % (passed, len(MUTATIONS)))
    return 0 if passed == len(MUTATIONS) else 1


if __name__ == "__main__":
    sys.exit(main())
