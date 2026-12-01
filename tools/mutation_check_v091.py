"""v0.91.0 变异校验：逐个直调任务也落事件日志，改坏必红。

铁律：真实改源码 → 跑测试 → 原文精确定位还原（不用 git restore）。
每个变异对应一个真实会犯的错，判据必须翻红。
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
CLIENT = os.path.join(ROOT, "app", "ai_client.py")
TESTS = ["tests/test_v091_direct_journal.py"]


def read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def run_tests():
    proc = subprocess.run(
        [PY, "-m", "pytest"] + TESTS + ["-q", "--no-header", "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True, timeout=180,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
    )
    tail = (proc.stdout + proc.stderr).strip().splitlines()[-1:] or [""]
    return proc.returncode == 0, tail[0]


MUTATIONS = [
    # 1. 删掉 run() 入口的任务日志绑定 → 退回 v0.88：直调任务 journal 恒空。
    ("1 删任务日志入口绑定", CLIENT,
     "            self._ensure_task_journal()\n            model_override = self.model_override",
     "            model_override = self.model_override"),
    # 2. 删掉直调动作 claim 记录 → 对账拿不到「已认领」事实。
    ("2 删直调 claim 记录", CLIENT,
     '                            self._task_journal_action(\n'
     '                                "claim", direct_source, name, arguments\n'
     '                            )\n'
     '                        matched_step = None',
     '                        matched_step = None'),
    # 3. 删掉直调 verified 记录 → 成功动作被当 reobserve 而非 skip。
    ("3 删直调 verified 记录", CLIENT,
     '                                self._task_journal_action(\n'
     '                                    "verified", direct_source, name, arguments,\n'
     '                                    verification="verified", execution_status="executed",\n'
     '                                )\n'
     '                            elif executed_unverified:',
     '                                pass\n'
     '                            elif executed_unverified:'),
    # 4. 拒绝动作记成 executed → 会被误判 reobserve（应 pending）。
    ("4 拒绝动作当成已执行", CLIENT,
     '                                    execution_status="failed" if not approved else "executed",',
     '                                    execution_status="executed",'),
    # 5. AgentRuntime 不复用任务日志 → 计划路径另建 journal，seq 分裂/两份文件。
    ("5 计划日志不与直调共享", CLIENT,
     '                journal=self.task_journal,\n'
     '            )\n'
     '            self._workflow_runtime = self.agent_runtime.workflow',
     '            )\n'
     '            self._workflow_runtime = self.agent_runtime.workflow'),
]


def main():
    print("=" * 66)
    print("v0.91.0 变异校验（全红才是好测试）")
    print("=" * 66)
    ok_all = True
    for name, path, old, new in MUTATIONS:
        original = read(path)
        if original.count(old) != 1:
            print(f"[SKIP] {name}：原文定位失败/不唯一（{original.count(old)} 次）")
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
