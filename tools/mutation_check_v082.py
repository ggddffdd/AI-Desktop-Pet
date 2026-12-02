"""v0.82.0 变异必红检查（桌面操控补齐：list_windows + 键鼠原语）。

每个变异点：备份 → 改坏源码 → 跑对应判据测试必须非 0 → 还原 → 跑测试必须绿。
脚本自行还原，绝不用 git restore（避免误伤其它改动）。

选点原则：避开有 fallback 的路径，每个改坏直接击穿一个明确断言。
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
TEST = "tests.test_desktop_control"

# (文件, 备份后缀, 原串, 改坏串, 说明)
MUTATIONS = [
    # ---- list_windows 只读列举 ----
    ("app/system_actions.py", ".bak-v082a1",
     "        if proc.casefold() in red_processes:\n"
     "            continue\n",
     "        if False:\n"
     "            continue\n",
     "A1 红区进程过滤失效（cmd/任务管理器被列出）"),
    ("app/system_actions.py", ".bak-v082a2",
     "        if right <= left or bottom <= top:  # 隐藏/零尺寸窗口跳过\n"
     "            continue\n"
     "        if folded and folded not in title.casefold() and folded not in proc.casefold():\n",
     "        if right <= left or bottom <= top:  # 隐藏/零尺寸窗口跳过\n"
     "            pass\n"
     "        if folded and folded not in title.casefold() and folded not in proc.casefold():\n",
     "A2 零尺寸窗口过滤失效（零尺寸窗口被列出）"),
    ("app/system_actions.py", ".bak-v082a3",
     "        if folded and folded not in title.casefold() and folded not in proc.casefold():\n"
     "            continue\n",
     "        if False:\n"
     "            continue\n",
     "A3 查询过滤失效（query 不过滤标题）"),
    # ---- window_control 精确标题 ----
    ("app/system_actions.py", ".bak-v082b1",
     "            if live_title != target:\n"
     "                raise ValueError(\"目标窗口标题已变化，请重新确认\")\n",
     "            if False:\n"
     "                raise ValueError(\"目标窗口标题已变化，请重新确认\")\n",
     "B1 精确标题复核失效（标题变了仍放行）"),
    # ---- 键鼠原语三段护栏 ----
    ("app/ui_actions.py", ".bak-v082c1",
     "    if isinstance(amount, bool) or not isinstance(amount, int) or not -10 <= amount <= 10 or amount == 0:\n"
     "        raise ValueError(\"滚轮格数必须是 -10 到 10 的非零整数（正数向下、负数向上）\")\n",
     "    if False:\n"
     "        raise ValueError(\"滚轮格数必须是 -10 到 10 的非零整数（正数向下、负数向上）\")\n",
     "C1 滚轮格数边界失效（amount=99 不再被拒）"),
    ("app/ui_actions.py", ".bak-v082c2",
     "            reason = coord_guard.guard_point(x, y, geometry)\n"
     "            if reason:\n"
     "                raise ValueError(f\"{label} 坐标被拒绝：{reason}\")\n",
     "            reason = coord_guard.guard_point(x, y, geometry)\n"
     "            if False:\n"
     "                raise ValueError(f\"{label} 坐标被拒绝：{reason}\")\n",
     "C2 坐标红区校验失效（终点落任务栏不再被拒）"),
    # ⚠️ `if not coord_guard.still_valid(baseline, now):` + 后面两行在
    # `_coord_revalidate_common`（坐标动作）和 `_click_text_revalidate`（回车点击）
    # 里各有一份，逐字相同。老锚只写到 raise，于是原文 2 次命中、定位器无法判定
    # 该改哪一处 → 这条变异被静默 SKIP（长久以来什么都没测）。
    # C3 指的是「回车点击后窗口移动仍能过复核」，所以锚必须带上点击分支独有的
    # `return label, {**current, "geometry": now}` 收尾，把替换钉在那一处。
    ("app/ui_actions.py", ".bak-v082c3",
     "    if not coord_guard.still_valid(baseline, now):\n"
     "        changed = coord_guard.changed_fields(baseline, now)\n"
     "        raise ValueError(\"屏幕几何已变化（\" + \"、\".join(changed) + \"），坐标可能点错，请重新确认\")\n"
     "    reason = coord_guard.guard_point(current.get(\"x\"), current.get(\"y\"), now)\n"
     "    if reason:\n"
     "        raise ValueError(f\"坐标复核被拒绝：{reason}\")\n"
     "    return label, {**current, \"geometry\": now}\n",
     "    if False:\n"
     "        changed = coord_guard.changed_fields(baseline, now)\n"
     "        raise ValueError(\"屏幕几何已变化（\" + \"、\".join(changed) + \"），坐标可能点错，请重新确认\")\n"
     "    reason = coord_guard.guard_point(current.get(\"x\"), current.get(\"y\"), now)\n"
     "    if reason:\n"
     "        raise ValueError(f\"坐标复核被拒绝：{reason}\")\n"
     "    return label, {**current, \"geometry\": now}\n",
     "C3 复核几何漂移失效（窗口移动仍通过复核）"),
    ("app/ui_actions.py", ".bak-v082c4",
     "        if now is None or not coord_guard.still_valid(baseline, now):\n"
     "            raise ValueError(\"执行前几何复核失败，坐标动作已取消\")\n",
     "        if False:\n"
     "            raise ValueError(\"执行前几何复核失败，坐标动作已取消\")\n",
     "C4 执行前几何复核失效（漂移仍执行）"),
]


def run_test():
    return subprocess.run(
        [PY, "-m", "unittest", TEST], cwd=ROOT,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode


def main():
    results = []
    for rel, bak, old, new, desc in MUTATIONS:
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
            red = run_test()
            with open(path, "w", encoding="utf-8") as f:
                f.write(original)
            green = run_test()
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
