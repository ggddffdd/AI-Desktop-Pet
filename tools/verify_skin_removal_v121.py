"""包内验证（v1.0.20）：从打包好的 EXE 里真导入 app.skins，真调用新函数。

验证三件事：
1. `available()` 真存在于包内字节码，能对真角色包返回 True；
2. `uninstall_skin()` 拒绝删内置 / 拒绝删当前使用 / 拒绝越界；
3. 合法用户包真能被删（send2trash mock 成搬移，不往系统回收站塞测试垃圾），
   且只删该删的目录。

所有路径重定向到临时目录，绝不碰真实 LOCALAPPDATA / dist 数据。
"""
import os
import sys
import tempfile
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from _pyz_loader import PyzFinder, extract_pyz  # noqa: E402

EXE = os.path.join(ROOT, "dist", "AI-Desktop-Pet", "AI-Desktop-Pet.exe")


def _install_loader():
    from PyInstaller.archive.readers import ZlibArchiveReader

    pyz = extract_pyz(EXE)
    sys.meta_path.insert(0, PyzFinder(ZlibArchiveReader(pyz)))
    import app.skins
    return app.skins


def main():
    if not os.path.isfile(EXE):
        raise SystemExit("找不到打包好的 EXE：%s" % EXE)
    skins = _install_loader()
    print("[OK] 从包内加载 app.skins → %s" % skins.__file__)

    tmp = tempfile.TemporaryDirectory()
    base = tmp.name
    builtin = os.path.join(base, "builtin")
    user = os.path.join(base, "userdata")
    os.makedirs(os.path.join(builtin, "pets"), exist_ok=True)
    os.makedirs(os.path.join(user, "pets"), exist_ok=True)

    # 包内 cfg.__file__ 是 <pyz>/...，EXAMPLE_PATH 解析不到真文件；
    # 先把 CONFIG_PATH 指向隔离目录的真 config，cfg.load/save 才走得通。
    import json

    isolated_config = os.path.join(base, "config.json")
    with open(isolated_config, "w", encoding="utf-8") as f:
        json.dump({"pet": {"current": "boss"}}, f)

    orig_resource, orig_app_data = skins.cfg.resource, skins.cfg.APP_DATA_DIR
    orig_config_path = skins.cfg.CONFIG_PATH
    try:
        skins.cfg.resource = lambda rel: os.path.join(builtin, rel)
        skins.cfg.APP_DATA_DIR = user
        skins.cfg.CONFIG_PATH = isolated_config

        def make_skin(root, name):
            folder = os.path.join(root, "pets", name)
            os.makedirs(os.path.join(folder, "gif"), exist_ok=True)
            with open(os.path.join(folder, "gif", "idle.gif"), "wb") as f:
                f.write(b"GIF89a" + b"\x00" * 32)
            return folder

        pack = make_skin(user, "pack-a")
        builtin_pack = make_skin(builtin, "boss")
        print("[OK] available('pack-a') =", skins.available("pack-a"))
        assert skins.available("pack-a") is True
        assert skins.available("not-there") is False

        # 拒绝内置
        try:
            skins.uninstall_skin("boss")
            raise AssertionError("包内竟然允许删内置形象")
        except ValueError as exc:
            assert "内置" in str(exc)
            print("[OK] 包内拒绝删内置：", exc)
        assert os.path.isdir(builtin_pack)

        # 拒绝越界
        for bad in ("../victim", "sub/pack"):
            try:
                skins.uninstall_skin(bad)
                raise AssertionError("包内竟然允许越界名：%s" % bad)
            except ValueError:
                pass
        print("[OK] 包内拒绝路径穿越")

        # 拒绝当前使用
        data = skins.cfg.load()
        data["pet"] = dict(data.get("pet", {}))
        data["pet"]["current"] = "pack-a"
        skins.cfg.save(data)
        try:
            skins.uninstall_skin("pack-a")
            raise AssertionError("包内竟然允许删正在使用的形象")
        except ValueError as exc:
            assert "正在使用" in str(exc)
            print("[OK] 包内拒绝删正在使用：", exc)

        # 切走后真删（mock send2trash 成搬移）
        data["pet"]["current"] = "boss"
        skins.cfg.save(data)

        def trash(path):
            os.rename(path, path + ".in-trash")

        with patch("send2trash.send2trash", side_effect=trash):
            got = skins.uninstall_skin("pack-a")
        assert got == "pack-a"
        assert not os.path.isdir(pack)
        assert os.path.isdir(pack + ".in-trash")
        print("[OK] 包内真删用户包并进回收站：", got)

        assert "pack-a" not in skins.list_skins()
        print("[OK] 包内删除后不再出现在 list_skins")
    finally:
        skins.cfg.resource = orig_resource
        skins.cfg.APP_DATA_DIR = orig_app_data
        skins.cfg.CONFIG_PATH = orig_config_path
        tmp.cleanup()

    print("\n包内验证全通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
