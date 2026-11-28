# -*- coding: utf-8 -*-
"""v0.68.0 变异必红：历史对话召回（RAG 方案A，FTS5 trigram 索引）。

用完即删。每条变异：改源码 → 目标测试必须红 → 还原 → 断言还原后全绿。
召回是脑层改动，变异重点守住：分词器（中文必须 trigram，unicode61 对中文
几乎全不命中）、当前会话过滤、role 过滤、严格有界、查询清洗、FTS 降级、
注入点 config 开关。
"""
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mutation_locate import resolve_mutation_path  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

MUTATIONS = [
    # R1: 分词器被换回 unicode61 → 中文查询不命中 → 判据红
    ("app/memory.py", ".bak-v068r1",
     " USING fts5(content, message_id UNINDEXED, role UNINDEXED, tokenize='trigram')",
     " USING fts5(content, message_id UNINDEXED, role UNINDEXED, tokenize='unicode61')",
     "tests.test_v068_recall", "R1 分词器换成 unicode61"),
    # R2: 当前会话过滤被改（!= → =，召回自己当前会话）→ 判据红
    ("app/memory.py", ".bak-v068r2",
     'AND m.session_id != ? ORDER BY bm25(" + _FTS_TABLE + ") LIMIT ?",',
     'AND m.session_id = ? ORDER BY bm25(" + _FTS_TABLE + ") LIMIT ?",',
     "tests.test_v068_recall", "R2 当前会话过滤被改"),
    # R3: role 过滤被去掉（assistant 回答注入）→ 判据红
    ("app/memory.py", ".bak-v068r3",
     "AND m.role='user' \"\n                    \"AND m.session_id != ?",
     "AND 1=1 \"\n                    \"AND m.session_id != ?",
     "tests.test_v068_recall", "R3 role 过滤被去掉"),
    # R4: 循环封顶被绕过（不无界）→ 判据红
    ("app/memory.py", ".bak-v068r4",
     "if count >= max_items:\n                parts.append(\"- （其余已省略）\")",
     "if False and count >= max_items:\n                parts.append(\"- （其余已省略）\")",
     "tests.test_v068_recall", "R4 条目封顶被绕过"),
    # R5a: 查询清洗被跳过（注入字符进 MATCH）→ 判据红
    ("app/memory.py", ".bak-v068r5a",
     "cleaned = _RECALL_CLEAN_RE.sub(\" \", text).strip()",
     "cleaned = text.strip()",
     "tests.test_v068_recall", "R5a 注入字符清洗被跳过"),
    # R5b: 短查询阈值被降（单字也召回）→ 判据红
    ("app/memory.py", ".bak-v068r5b",
     "_RECALL_TRIGRAM_LEN = 3",
     "_RECALL_TRIGRAM_LEN = 1",
     "tests.test_v068_recall", "R5b 短查询阈值被降"),
    # R5c: 三字片段上限被去掉（无界）→ 判据红
    ("app/memory.py", ".bak-v068r5c",
     "return tokens[:_RECALL_MAX_TRIGRAMS]",
     "return tokens",
     "tests.test_v068_recall", "R5c 片段上限被去掉"),
    # R6: FTS 不可用不再静默降级（抛异常阻塞主流程）→ 判据红
    ("app/memory.py", ".bak-v068r6",
     "except Exception:\n            return \"\"\n        header = \"【历史对话召回",
     "except Exception:\n            raise\n        header = \"【历史对话召回",
     "tests.test_v068_recall", "R6 FTS 降级被破坏"),
    # R7: 注入点 config 开关失效（关闭仍注入）→ 判据红
    ("app/chat_panel.py", ".bak-v068r7",
     'if sys_cfg.get("recall_enabled", True):',
     "if True:",
     "tests.test_v068_recall", "R7 注入点开关失效"),
]


def run(target):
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
