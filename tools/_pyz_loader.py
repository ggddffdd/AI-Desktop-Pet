"""从打包好的 EXE 里解出 PYZ，用 import hook 让 `app.*` 模块按需从包内字节码加载。

为什么不用「按名字排序 exec」：模块之间有依赖（app.ai_client 依赖
app.provider_adapter），字典序不等于依赖序，硬排必然 ImportError。
装一个 MetaPathFinder 交给 Python 自己按 import 顺序解析，才是真实导入路径。

用途：验证「打包进包内的字节码」真的能跑——不是查字符串，而是真 import、
真调用、真落盘。比对着 PYZ 做字符串搜索可靠得多。

用法：
    python tools/_pyz_loader.py <exe路径> <模块名> [--call 表达式] [--dir 隔离目录]
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import types
from importlib.abc import Loader, MetaPathFinder
from importlib.machinery import ModuleSpec


def extract_pyz(exe_path: str) -> str:
    """从 onedir 的 EXE 里取出 PYZ.pyz，落到临时目录，返回路径。"""
    from PyInstaller.archive.readers import CArchiveReader

    car = CArchiveReader(exe_path)
    pyz_name = next((n for n in car.toc if n.endswith("PYZ.pyz")), None)
    if not pyz_name:
        raise SystemExit(f"EXE 里找不到 PYZ.pyz：{exe_path}")
    data = car.extract(pyz_name)
    folder = tempfile.mkdtemp(prefix="pet_pyz_")
    path = os.path.join(folder, "PYZ.pyz")
    with open(path, "wb") as handle:
        handle.write(data)
    return path


class PyzFinder(MetaPathFinder, Loader):
    """只接管 root 包（默认 app），其余交回标准链路。"""

    def __init__(self, reader, root: str = "app"):
        self.reader = reader
        self.root = root
        self.names = set(reader.toc)

    # ---- MetaPathFinder ----
    def find_spec(self, fullname, path=None, target=None):
        if fullname != self.root and not fullname.startswith(self.root + "."):
            return None
        if fullname not in self.names:
            return None
        return ModuleSpec(fullname, self, is_package=self._is_package(fullname))

    # ---- Loader ----
    def _is_package(self, fullname: str) -> bool:
        prefix = fullname + "."
        return any(n.startswith(prefix) for n in self.names)

    def create_module(self, spec):
        return None                      # 用默认 ModuleType

    def exec_module(self, module):
        code = self.reader.extract(module.__name__)
        module.__file__ = f"<pyz>/{module.__name__.replace('.', '/')}.py"
        exec(code, module.__dict__)       # noqa: S102 - 执行的是本项目自己的字节码


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("exe")
    parser.add_argument("module")
    parser.add_argument("--call", default="", help="要 eval 的表达式，命名空间为该模块")
    parser.add_argument("--dir", default="", help="PET_JOURNAL_DIR 指向的隔离目录")
    args = parser.parse_args()

    if args.dir:
        os.environ["PET_JOURNAL_DIR"] = args.dir

    from PyInstaller.archive.readers import ZlibArchiveReader

    pyz_path = extract_pyz(args.exe)
    sys.meta_path.insert(0, PyzFinder(ZlibArchiveReader(pyz_path)))

    import importlib
    module = importlib.import_module(args.module)
    print(f"[OK] 从包内加载 {args.module} → {module.__file__}")

    if args.call:
        print(f"[CALL] {args.call}")
        print(repr(eval(args.call, module.__dict__)))    # noqa: S307 - 本地验证脚本
    return 0


if __name__ == "__main__":
    sys.exit(main())
