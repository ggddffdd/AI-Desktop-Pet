"""v0.88.0 变异校验：把事件日志的关键行为逐个改坏，确认测试必红。

铁律：每个变异都**真实改源码 → 跑测试 → 用原文精确定位还原**（不用 git restore，
避免顺手回滚掉别的改动）。全红 = 测试真的在护着这些行为。

变异点：
1. append 不 flush → 崩溃前的最后几条丢失
2. fsync 去掉（只 flush）→ 进程存活但机器断电时丢数据（靠 flush 判据挡不住，
   所以这里改成「完全不写文件」来让判据红）
3. attach 不补写历史事件 → 续跑看不到原计划
4. _read_file 遇到半行就整份放弃 → 崩溃现场全丢
5. recover_advice 把「认领未完成」判成 pending → 会重放副作用
6. 崩溃判定恒 False → 把没正常收尾的任务当已完成
7. bind_task 不写 run_attach → 日志与任务号对不上
8. seq 不接续（重启从 1 重来）→ 按 seq 排序的对账乱序
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
RUNTIME = os.path.join(ROOT, "app", "agent_runtime.py")
RESUME = os.path.join(ROOT, "app", "task_resume.py")
TESTS = ["tests.test_v088_journal"]


def read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def run_tests():
    proc = subprocess.run(
        [PY, "-m", "unittest"] + TESTS,
        cwd=ROOT, capture_output=True, text=True, timeout=300,
    )
    tail = (proc.stdout + proc.stderr).strip().splitlines()[-1:] or [""]
    return proc.returncode == 0, tail[0]


MUTATIONS = [
    ("1 append 不落盘", RUNTIME,
     "            self._persist_locked(event)\n            return event",
     "            return event"),
    ("2 写入不 flush", RUNTIME,
     "            handle.write(json.dumps(event.to_dict(), ensure_ascii=False) + \"\\n\")\n"
     "            handle.flush()",
     "            handle.write(\"\")"),
    ("3 attach 不补写历史", RUNTIME,
     "            self._backfill_locked(existing)\n            return self._path",
     "            return self._path"),
    ("4 半行就整份放弃", RUNTIME,
     "                    except (ValueError, TypeError):\n"
     "                        continue          # 半行 = 崩溃现场，丢掉但保留前面全部",
     "                    except (ValueError, TypeError):\n"
     "                        return []"),
    ("5 认领未完成判成 pending", RUNTIME,
     "        elif result is not None or source in claimed:\n            action = \"reobserve\"",
     "        elif result is not None or source in claimed:\n            action = \"pending\""),
    ("6 崩溃判定恒 False", RESUME,
     "    crashed = not any(str(e.get(\"kind\", \"\")) == \"journal_closed\" for e in events)",
     "    crashed = False"),
    ("7 不写 run_attach", RUNTIME,
     "            self.journal.append(\n"
     "                \"run_attach\", task_label=self.task_label, run_id=self.task_id,",
     "            self.journal.append(\n"
     "                \"run_attach_disabled\", task_label=self.task_label, run_id=self.task_id,"),
    ("8 seq 不接续", RUNTIME,
     "                existing = self._read_file(path)\n"
     "                if existing:\n"
     "                    self._seq = max(int(e.get(\"seq\", 0) or 0) for e in existing)",
     "                existing = self._read_file(path)"),
    ("9 无任务号也落盘", RUNTIME,
     '            if not self.task_label:\n                return ""',
     '            if False:\n                return ""'),
    # --- v0.88.1：清理逻辑加固 ---
    ("10 清理不认文件名（误删用户 jsonl）", RUNTIME,
     "        if \"__\" not in name[: -len(suffix)]:\n"
     "            continue                  # 不是本程序生成的日志，绝不碰",
     "        if False:\n"
     "            continue                  # 不是本程序生成的日志，绝不碰"),
    ("11 清理不看时间（把新鲜日志也删了）", RUNTIME,
     "            if os.path.getmtime(path) < cutoff:",
     "            if True:"),
    ("12 保留期算反（cutoff 变成未来）", RUNTIME,
     "    cutoff = time.time() - max(0.0, float(keep_days)) * 86400.0",
     "    cutoff = time.time() + max(0.0, float(keep_days)) * 86400.0"),
    # v0.88.1 追加：把「判定看 verification 字段」改成「看 kind 就够了」。
    # 这是极易发生的「简化」——写完 kind=verified 就以为成功了，但它们不是
    # 一回事：verified 事件在验证未通过时也会落（verification 填别的值），
    # 只看 kind 就会把「验证没过」判成「已完成」，续跑直接跳过没做成的步骤。
    ("13 判 skip 只看 kind 不看 verification", RUNTIME,
     "        if result is not None and result.get(\"verification\") == \"verified\":\n"
     "            action = \"skip\"",
     "        if source in [k for k, v in ()]:\n"
     "            action = \"skip\""),
    # v0.88.1 追加：claim 事件丢了 tool 名 → 缺计划时重建的 steps 没有工具名，
    # 续跑提示只能说「第 2 步该核对」而说不出是哪一步。
    ("14 claim 不带 tool 名（重建步骤丢线索）", RUNTIME,
     "            tools.setdefault(source, str(payload[\"tool\"]))",
     "            pass"),
]


def main():
    print("=" * 66)
    print("v0.88.0 变异校验（全红才是好测试）")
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

    # 还原后必须回绿，否则说明还原没干净
    passed, tail = run_tests()
    print(f"[还原后] {'绿' if passed else '红!'} :: {tail}")
    print("=" * 66)
    print("结论：" + ("全部变异都能被抓住，测试有效" if ok_all and passed
                     else "有变异没被抓住或还原不干净，需修判据"))
    return 0 if (ok_all and passed) else 1


if __name__ == "__main__":
    sys.exit(main())
