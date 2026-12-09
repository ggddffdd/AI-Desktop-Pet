"""v1.0.20 变异验证：角色包删除与形象切换的每条判据都必须能抓住对应改坏。

M1 删掉 skins.available → 「available 存在」「apply_skin 可用」必须红。
M2 删掉 uninstall 的回收站调用（改成 os.remove 直删）→ 「走回收站」必须红。
M3 去掉内置形象拒绝 → 「拒绝内置包」必须红。
M4 去掉「正在使用」拒绝 → 「拒绝当前使用」必须红。
M5 去掉路径越界校验 → 「拒绝路径穿越」必须红。
M6 回收站失败时静默吞掉（不抛）→ 「fail closed」必须红。
M7 把 pet.svg 识别去掉（内置默认雪糕从下拉消失）→ 「svg-only 被收录」必须红。

还原一律写回原文 + 字节级核对，绝不用 git restore。
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
SKINS = ROOT / "app" / "skins.py"
TESTS = "tests.test_skin_removal_v121"

MUTATIONS = [
    {
        "id": "M1",
        "desc": "删掉 skins.available（apply_skin 重新 AttributeError）",
        "file": SKINS,
        "old": (
            '    return bool(name) and name in list_skins()\n'
            "\n"
            "\n"
            "def _user_skin_dir(name):\n"
        ),
        "new": (
            "    # MUTATION: available 被删\n"
            "\n"
            "\n"
            "def _user_skin_dir(name):\n"
        ),
        "tests": [
            f"{TESTS}.AvailableTests.test_available_exists_on_skins_module",
            f"{TESTS}.AvailableTests.test_available_true_for_user_and_builtin",
        ],
    },
    {
        "id": "M2",
        "desc": "回收站调用换成 os.remove 直删（不可还原）",
        "file": SKINS,
        "old": (
            "    import send2trash  # 延迟导入：打包已显式收录；失败即抛，绝不退回 os.remove\n"
            "\n"
            "    send2trash.send2trash(target)\n"
            "    return name\n"
        ),
        "new": (
            "    # MUTATION: 直接永久删除，不进回收站\n"
            "    import shutil\n"
            "\n"
            "    shutil.rmtree(target)\n"
            "    return name\n"
        ),
        "tests": [
            f"{TESTS}.UninstallHappyPathTests.test_uninstall_moves_user_pack_to_trash_and_returns_name",
            f"{TESTS}.UninstallHappyPathTests.test_uninstall_then_not_listed",
        ],
    },
    {
        "id": "M3",
        "desc": "去掉内置形象拒绝（内置包也能被删）",
        "file": SKINS,
        "old": (
            '        if _find_pet_dir(name):\n'
            '            raise ValueError("内置形象不能删除")\n'
        ),
        "new": (
            "        # MUTATION: 内置形象不再拒绝\n"
            "        pass\n"
        ),
        "tests": [
            f"{TESTS}.UninstallRefusalTests.test_refuses_builtin_pack",
        ],
    },
    {
        "id": "M4",
        "desc": "去掉「正在使用」拒绝（删掉当前形象）",
        "file": SKINS,
        "old": (
            '    if pet_cfg.get("current") == name:\n'
            '        raise ValueError("不能删除当前正在使用的形象，请先切换到别的形象")\n'
        ),
        "new": "    # MUTATION: 正在使用也不拒绝\n",
        "tests": [
            f"{TESTS}.UninstallRefusalTests.test_refuses_currently_used_pack",
        ],
    },
    {
        "id": "M5",
        "desc": "去掉路径越界校验（可越界删任意目录）",
        "file": SKINS,
        "old": (
            "    try:\n"
            "        if os.path.commonpath([base, target]) != base:\n"
            "            return None\n"
            "    except ValueError:\n"
            "        return None\n"
        ),
        "new": "    # MUTATION: 越界校验被删\n",
        "tests": [
            f"{TESTS}.UninstallRefusalTests.test_refuses_path_traversal",
        ],
    },
    {
        "id": "M6",
        "desc": "回收站失败时静默吞掉（谎报成功）",
        "file": SKINS,
        "old": "    send2trash.send2trash(target)\n",
        "new": (
            "    try:  # MUTATION: 失败也当成功\n"
            "        send2trash.send2trash(target)\n"
            "    except Exception:\n"
            "        pass\n"
        ),
        "tests": [
            f"{TESTS}.UninstallRefusalTests.test_fail_closed_when_trash_unavailable",
        ],
    },
    {
        "id": "M7",
        "desc": "去掉 pet.svg 识别（雪糕从下拉消失）",
        "file": SKINS,
        "old": (
            "    for base in (\"pet.png\", \"pet.svg\"):\n"
            "        if os.path.isfile(os.path.join(folder, base)):\n"
            "            return True\n"
        ),
        "new": (
            "    # MUTATION: 不再识别 pet.svg\n"
            "    if os.path.isfile(os.path.join(folder, \"pet.png\")):\n"
            "        return True\n"
        ),
        "tests": [
            f"{TESTS}.AvailableTests.test_builtin_svg_only_skin_is_listed",
        ],
    },
]


def run_tests(test_ids):
    proc = subprocess.run(
        [PY, "-m", "pytest", *test_ids, "-q", "--no-header", "-p", "no:cacheprovider"],
        capture_output=True, text=True, timeout=900, cwd=str(ROOT),
    )
    return proc.returncode != 0, proc.stdout[-1500:]


def _baseline_targets():
    """把各条变异登记的测试 id 还原成目标测试文件——基线跑整份文件。

    工单要求基线跑「脚本自己的目标测试文件」；只跑 id 的话，往目标文件里
    新加的用例不在基线里，闸门会漏（破坏性验证就测不出来）。
    """
    files = []
    for mut in MUTATIONS:
        for test_id in mut["tests"]:
            head = test_id.split("::")[0]
            if not head.endswith(".py"):
                parts = head.split(".")
                head = ""
                for size in range(len(parts), 0, -1):
                    candidate = "/".join(parts[:size]) + ".py"
                    if (ROOT / candidate).exists():
                        head = candidate
                        break
                if not head:
                    head = test_id  # 认不出来就原样交给 pytest，让它自己报错
            if head not in files:
                files.append(head)
    return files


def main():
    # 开局基线闸门（照抄 v117/v114）：基线本身红（环境病/判据坏）时，每条变异
    # 都会显示「抓住」，那是假红。必须在任何变异注入、任何源码修改之前跑；
    # 基线不绿直接拒跑，不输出任何 RED/MISS 变异结论。
    baseline_targets = _baseline_targets()
    try:
        baseline_red, baseline_tail = run_tests(baseline_targets)
    except RuntimeError as exc:
        print("基线不绿，变异无意义，先修判据（判据没跑起来：%s）" % exc)
        return 2
    baseline_rc = 1 if baseline_red else 0
    print("基线 %s returncode=%d（应为 0）" % (baseline_targets, baseline_rc))
    if baseline_rc != 0:
        print("基线不绿，变异无意义，先修判据")
        print(baseline_tail[-1500:])
        return 2

    original = SKINS.read_bytes()
    results = []
    try:
        for m in MUTATIONS:
            src = SKINS.read_text(encoding="utf-8")
            n = src.count(m["old"])
            assert n == 1, f"{m['id']} 锚命中 {n} 次（必须恰为 1）"
            SKINS.write_text(src.replace(m["old"], m["new"], 1), encoding="utf-8")

            red, tail = run_tests(m["tests"])
            results.append((m["id"], m["desc"], red))
            print(f"{'RED  OK' if red else 'MISS!!'} {m['id']} {m['desc']}")
            if not red:
                print("  判据没变红：", tail[-600:])

            SKINS.write_bytes(original)
            assert SKINS.read_bytes() == original, f"{m['id']} 还原不干净"
    finally:
        SKINS.write_bytes(original)

    all_ids = [t for m in MUTATIONS for t in m["tests"]]
    green, tail = run_tests(all_ids)
    print(f"\n还原后全绿: {green}")
    if not green:
        print(tail[-1200:])

    missed = [r for r in results if not r[2]]
    print(f"\n变异 {len(results) - len(missed)}/{len(results)} 全红")
    return 1 if (missed or not green) else 0


if __name__ == "__main__":
    sys.exit(main())
