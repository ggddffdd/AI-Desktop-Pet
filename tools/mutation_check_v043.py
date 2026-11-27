# -*- coding: utf-8 -*-
"""v0.43.0 变异验证：角色包持久化（写入用户根 + 双根合并读 + 渲染回落），
各改动点改坏必红、字节级还原。铁律：绝不用 git restore。
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _mutation_locate import resolve_mutation_path  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

MUTATIONS = [
    {
        "name": "A. 用户根退回只读资源根（写入落点错）",
        "file": "app/skins.py",
        "old": '    return os.path.join(cfg.APP_DATA_DIR, "pets")\n',
        "new": '    return cfg.resource("pets")  # MUTATION: 写回会被重建的只读根\n',
        "tests": [
            "tests.test_skin_persistence.RootLayoutTests.test_user_root_is_appdata_pets_not_resource_root",
        ],
    },
    {
        "name": "B. 根查找顺序颠倒（内置根优先，用户包被遮蔽）",
        "file": "app/skins.py",
        "old": '    return [user_pets_root(), pets_root()]\n',
        "new": '    return [pets_root(), user_pets_root()]  # MUTATION: 内置优先\n',
        "tests": [
            "tests.test_skin_persistence.RootLayoutTests.test_root_list_puts_user_first",
            "tests.test_skin_persistence.MergeReadTests.test_resolve_asset_prefers_user_then_falls_back_to_builtin",
        ],
    },
    {
        "name": "C. list_skins 只扫内置根（导入包不再可见）",
        "file": "app/skins.py",
        "old": '    for root in _root_list():\n        try:\n            entries = sorted(os.listdir(root))\n',
        "new": '    for root in [pets_root()]:  # MUTATION: 只扫内置\n        try:\n            entries = sorted(os.listdir(root))\n',
        "tests": [
            "tests.test_skin_persistence.MergeReadTests.test_list_skins_merges_both_roots",
            "tests.test_skin_persistence.InstallPersistenceTests.test_pack_survives_builtin_root_rebuild",
        ],
    },
    {
        "name": "D. 安装落点退回内置根（包被下次打包冲掉）",
        "file": "app/skins.py",
        "old": '        dest = os.path.join(user_pets_root(), dest_name)\n',
        "new": '        dest = os.path.join(pets_root(), dest_name)  # MUTATION\n',
        "tests": [
            "tests.test_skin_persistence.InstallPersistenceTests.test_install_lands_in_user_root",
        ],
    },
    {
        "name": "E. 唯一命名不再检查内置根（导入包可覆盖内置名）",
        "file": "app/skins.py",
        "old": '        return any(os.path.exists(os.path.join(root, name)) for root in _root_list())\n',
        "new": '        return os.path.exists(os.path.join(user_pets_root(), name))  # MUTATION: 只看用户根\n',
        "tests": [
            "tests.test_skin_persistence.InstallPersistenceTests.test_install_uniqueness_checks_builtin_names",
        ],
    },
    {
        "name": "F. 渲染器底图取素材退回只读根（用户包底图丢失）",
        "file": "app/pet_sprite.py",
        "old": '            path = skins.resolve_pet_asset(name, filename)\n',
        "new": '            path = cfg.resource(os.path.join("pets", name, filename))  # MUTATION\n',
        "tests": [
            "tests.test_skin_persistence.ArtworkTests.test_artwork_loads_pack_from_user_root",
        ],
    },
    {
        "name": "G. 渲染器动画取素材退回只读根（用户包动画丢失）",
        "file": "app/pet_sprite.py",
        "old": '        gif_dir = skins.resolve_pet_asset(name, "gif")\n',
        "new": '        gif_dir = cfg.resource(os.path.join("pets", name, "gif"))  # MUTATION\n',
        "tests": [
            "tests.test_skin_persistence.ArtworkTests.test_artwork_loads_pack_from_user_root",
        ],
    },
]


def run_test(target):
    result = subprocess.run(
        [PY, "-m", "unittest", target], cwd=ROOT,
        capture_output=True, text=True, timeout=180,
    )
    return result.returncode, (result.stderr or result.stdout)[-1200:]


def main():
    failed = []
    for mutation in MUTATIONS:
        path = resolve_mutation_path(ROOT, mutation["file"], mutation["old"])
        with open(path, "r", encoding="utf-8") as fh:
            original = fh.read()
        count = original.count(mutation["old"])
        if count != 1:
            failed.append((mutation["name"], f"变异点数量异常：{count}（预期 1）"))
            continue
        try:
            mutated = original.replace(mutation["old"], mutation["new"], 1)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(mutated)
            for target in mutation["tests"]:
                code, output = run_test(target)
                if code == 0:
                    failed.append((mutation["name"], f"判据没变红：{target}"))
                    print(f"  [FAIL] {target}\n{output}")
                else:
                    print(f"  [RED OK] {target}")
        finally:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(original)
        for target in mutation["tests"]:
            code, output = run_test(target)
            if code != 0:
                failed.append((mutation["name"], f"还原后判据仍红：{target}"))
                print(f"  [RESTORE FAIL] {target}\n{output}")
            else:
                print(f"  [RESTORED GREEN] {mutation['name']} :: {target}")

    print("\n=== 变异验证汇总 ===")
    if failed:
        for name, reason in failed:
            print(f"FAIL  {name}: {reason}")
        return 1
    print(f"PASS  {len(MUTATIONS)}/{len(MUTATIONS)} 轮改坏必红 + 还原必绿")
    return 0


if __name__ == "__main__":
    sys.exit(main())
