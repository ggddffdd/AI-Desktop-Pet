"""v0.81.0 变异必红检查（本地文档内容全文检索）。

每个变异点：备份 → 改坏源码 → 跑对应判据测试必须返回非 0 → 还原 → 跑测试必须绿。
脚本自行还原，绝不用 git restore（避免误伤其它改动）。

选点原则（踩坑教训）：避开有 fallback 的路径。例如「FTS 查不到会回退 LIKE」
这类双通道不能只改坏 FTS；「超大文件被跳过」还被 document_reader 的 2MB 上限
兜底，也不能只改坏 size 检查。每个改坏都选直接击穿单一断言的位置。
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

# (文件, 备份后缀, 原串, 改坏串, 判据测试模块, 说明)
MUTATIONS = [
    # ---- 引擎：白名单 / 增量 / 切片 ----
    ("app/file_index.py", ".bak-v081a1",
     # v0.92.0 在这里加了 skipped_count += 1（修死代码），原锚缺这一行已对不上。
     "            if ext not in (document_reader.TEXT_EXTENSIONS\n"
     "                           | document_reader.OFFICE_EXTENSIONS\n"
     "                           | document_reader.PDF_EXTENSIONS):\n"
     "                skipped_count += 1\n"
     "                continue\n",
     "            if ext == '__never__':  # MUTATION\n"
     "                skipped_count += 1\n"
     "                continue\n",
     "tests.test_content_index",
     "A1 格式白名单失效（PNG 图片被放行进入内容索引）"),
    ("app/file_index.py", ".bak-v081a3",
     # v0.92.0 加了 skipped_count += 1，原锚缺这一行。
     '            if state is not None and str(state["fingerprint"]) == fingerprint:\n'
     "                skipped_count += 1\n"
     "                continue\n",
     "            if False:  # MUTATION\n"
     "                skipped_count += 1\n"
     "                continue\n",
     "tests.test_content_index",
     "A3 增量指纹失效（未变文件被反复索引）"),
    ("app/file_index.py", ".bak-v081a4",
     "    if not text.strip():\n"
     "        return []\n"
     "    size = max(200, min(4000, int(size)))\n",
     "    if not text.strip():\n"
     "        return ['伪造切片']\n"
     "    size = max(200, min(4000, int(size)))\n",
     "tests.test_content_index",
     "A4 空白文本不产切片判据失效"),
    # ---- 检索：FTS/LIKE/片段（选无 fallback 的落点）----
    ("app/file_index.py", ".bak-v081b1",
     "        with self._lock:\n"
     "            rows = []\n"
     "            if self._content_fts_enabled:\n",
     "        with self._lock:\n"
     "            return []\n"
     "            rows = []\n"
     "            if self._content_fts_enabled:\n",
     "tests.test_content_index",
     "B1 检索直接返回空（FTS/LIKE 双通道都被绕过）"),
    ("app/file_index.py", ".bak-v081b2",
     "            if not rows:\n"
     "                rows = self._conn.execute(\n"
     "                    like_sql, like_params + [limit * 4]\n"
     "                ).fetchall()\n",
     "            if False:\n"
     "                rows = self._conn.execute(\n"
     "                    like_sql, like_params + [limit * 4]\n"
     "                ).fetchall()\n",
     "tests.test_content_index",
     "B2 LIKE 降级失效（FTS 不可用时搜不到）"),
    ("app/file_index.py", ".bak-v081b3",
     "        pos = text.lower().find(needle.lower()) if needle else -1\n"
     "        if pos < 0:\n",
     "        pos = -1\n"
     "        if pos < 0:\n",
     "tests.test_content_index",
     "B3 片段居中失效（命中词不在片段里）"),
    # ---- 工具接线 ----
    ("app/ai_client.py", ".bak-v081c1",
     '        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 200:\n'
     '            raise ValueError("检索文本必须是 1 到 200 个字符")\n',
     "        if False:\n"
     '            raise ValueError("检索文本必须是 1 到 200 个字符")\n',
     "tests.test_content_index",
     "C1 工具参数校验失效（超长 query 不再被拒）"),
    ("app/ai_client.py", ".bak-v081c2",
     "            index.index_content()\n"
     "            results = index.search_content(query, extension, days, limit)\n",
     "            results = index.search_content(query, extension, days, limit)\n",
     "tests.test_content_index",
     "C2 工具分支漏建内容索引（index_content 未被调用）"),
]


def run_test(module):
    return subprocess.run(
        [PY, "-m", "unittest", module], cwd=ROOT,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode


def main():
    results = []
    for rel, bak, old, new, test_module, desc in MUTATIONS:
        path = os.path.join(ROOT, rel)
        backup = path + bak
        if os.path.exists(backup):
            print(f"FAIL {desc}: 备份已存在 {backup}")
            return 1
        with open(path, "r", encoding="utf-8") as f:
            original = f.read()
        if old not in original:
            print(f"FAIL {desc}: 注入点未找到")
            return 1
        shutil.copy2(path, backup)
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(original.replace(old, new, 1))
            red = run_test(test_module)
            with open(path, "w", encoding="utf-8") as f:
                f.write(original)
            green = run_test(test_module)
            ok = red != 0 and green == 0
            results.append(ok)
            print(f"{'OK  ' if ok else 'FAIL'} {desc}: red={red} green={green}")
        finally:
            if os.path.exists(backup):
                if not os.path.exists(path):
                    shutil.copy2(backup, path)
                os.remove(backup)
    passed = sum(results)
    print(f"\n{passed}/{len(results)} mutations detected")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
