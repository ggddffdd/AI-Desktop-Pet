# -*- coding: utf-8 -*-
"""校正桌面快捷方式，使其指向当前打包目录（纯 pywin32 库调用，不走命令行）。

背景：桌面「小伴桌宠.lnk」曾指向 11/24 的旧归档目录 old-20261124-014758，
用户一直启动的是修复前的老 EXE（唤醒词 accept_waveform bug、老提示词），
而 build.ps1 每次只归档旧目录、写固定新目录，从不修正快捷方式。

v0.45.0 修正：
- 读快捷方式原来走 WScript.Shell，在本机抛「Win32 exception occurred releasing
  IUnknown」，在备份和改写之前就退出——自愈从未生效，且不改变打包退出码以外的
  任何可见结果。现在读写都走 IShellLinkW（实测可用）。
- 指向已经正确时不改写：改写会把图标重置成 EXE 自带图标，冲掉用户自定义图标。

行为：
- 指向已正确 → 只报告，返回 0，不生成备份、不写文件
- 指向不对 → 备份原 lnk 到 dist/小伴桌宠.lnk.bak-<timestamp>，改写后读回验证，
  任何一步失败都还原备份
"""
import os
import shutil
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DESKTOP_LNK = os.path.join(
    os.environ.get("USERPROFILE") or os.path.expanduser("~"),
    "Desktop", "小伴桌宠.lnk",
)
NEW_EXE = os.path.join(ROOT, "dist", "AI-Desktop-Pet", "AI-Desktop-Pet.exe")


def _load_link(path):
    """用 IShellLinkW + IPersistFile 载入 .lnk，返回 (目标, 工作目录)。"""
    import pythoncom
    from win32com.shell import shell

    pythoncom.CoInitialize()
    try:
        sl = pythoncom.CoCreateInstance(
            shell.CLSID_ShellLink, None,
            pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLinkW,
        )
        sl.QueryInterface(pythoncom.IID_IPersistFile).Load(path, 1)
        return sl.GetPath(1024)[0], sl.GetWorkingDirectory()
    finally:
        pythoncom.CoUninitialize()


def read_target(path):
    """读 .lnk 的 (目标, 工作目录)。"""
    return _load_link(path)


def _same(a, b):
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def target_is_correct(target, workdir, exe, dir_):
    return _same(target or "", exe) and _same(workdir or "", dir_)


def write_target(path, exe, workdir):
    import pythoncom
    from win32com.shell import shell

    pythoncom.CoInitialize()
    try:
        sl = pythoncom.CoCreateInstance(
            shell.CLSID_ShellLink, None,
            pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLinkW,
        )
        sl.SetPath(exe)
        sl.SetWorkingDirectory(workdir)
        sl.SetIconLocation(exe, 0)
        pf = sl.QueryInterface(pythoncom.IID_IPersistFile)
        pf.Save(path, 0)
    finally:
        pythoncom.CoUninitialize()


def main():
    lnk, exe = DESKTOP_LNK, NEW_EXE
    new_dir = os.path.dirname(exe)
    if not os.path.isfile(exe):
        print("新 EXE 不存在，拒绝修改快捷方式：", exe)
        return 1
    if not os.path.isfile(lnk):
        print("桌面快捷方式不存在：", lnk)
        return 1

    old_target, old_workdir = read_target(lnk)
    print("OLD Target:", old_target)
    print("OLD WorkDir:", old_workdir)
    if target_is_correct(old_target, old_workdir, exe, new_dir):
        print("OK：快捷方式已经指向当前打包目录，未做改动（保留原图标）。")
        return 0

    backup = os.path.join(
        ROOT, "dist", "小伴桌宠.lnk.bak-" + time.strftime("%Y%m%d-%H%M%S"),
    )
    shutil.copy2(lnk, backup)
    print("备份:", backup)

    try:
        write_target(lnk, exe, new_dir)
        new_target, new_workdir = read_target(lnk)
        print("NEW Target:", new_target)
        print("NEW WorkDir:", new_workdir)
        if not _same(new_target, exe):
            raise RuntimeError("写回后 Target 校验失败：" + new_target)
        if not _same(new_workdir, new_dir):
            raise RuntimeError("写回后 WorkingDirectory 校验失败：" + new_workdir)
    except Exception as exc:
        shutil.copy2(backup, lnk)
        print("失败已还原备份：", exc)
        return 1

    print("OK：快捷方式已指向新 EXE，旧版本不再被启动。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
