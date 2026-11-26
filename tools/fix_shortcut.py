# -*- coding: utf-8 -*-
"""重建桌面快捷方式，指向当前打包目录（不依赖 COM 命令行 / WScript.Shell）。

背景：桌面「小伴桌宠.lnk」曾指向 11/24 的旧归档目录 old-20261124-014758，
用户一直启动的是修复前的老 EXE（唤醒词 accept_waveform bug、老提示词），
而 build.ps1 每次只归档旧目录、写固定新目录，从不修正快捷方式。

用 pywin32 的 IShellLinkW 直接写 .lnk，纯库调用：
- 备份原 lnk 到 dist/小伴桌宠.lnk.bak-<timestamp>
- TargetPath / WorkingDirectory / IconLocation 指向固定新目录
- 写回后读回验证，任何一步失败都还原备份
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
NEW_DIR = os.path.dirname(NEW_EXE)


def read_target(path):
    import pythoncom
    from win32com.client import Dispatch

    pythoncom.CoInitialize()
    try:
        shell = Dispatch("WScript.Shell")
        link = shell.CreateShortcut(path)
        return link.TargetPath, link.WorkingDirectory
    finally:
        pythoncom.CoUninitialize()


def write_target(path, exe, workdir):
    import pythoncom
    from win32com.shell import shell, shellcon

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
    if not os.path.isfile(NEW_EXE):
        print("新 EXE 不存在，拒绝修改快捷方式：", NEW_EXE)
        return 1
    if not os.path.isfile(DESKTOP_LNK):
        print("桌面快捷方式不存在：", DESKTOP_LNK)
        return 1

    old_target, old_workdir = read_target(DESKTOP_LNK)
    print("OLD Target:", old_target)
    print("OLD WorkDir:", old_workdir)

    backup = os.path.join(
        ROOT, "dist", "小伴桌宠.lnk.bak-" + time.strftime("%Y%m%d-%H%M%S"),
    )
    shutil.copy2(DESKTOP_LNK, backup)
    print("备份:", backup)

    try:
        write_target(DESKTOP_LNK, NEW_EXE, NEW_DIR)
        new_target, new_workdir = read_target(DESKTOP_LNK)
        print("NEW Target:", new_target)
        print("NEW WorkDir:", new_workdir)
        if os.path.normcase(new_target) != os.path.normcase(NEW_EXE):
            raise RuntimeError("写回后 Target 校验失败：" + new_target)
        if os.path.normcase(new_workdir) != os.path.normcase(NEW_DIR):
            raise RuntimeError("写回后 WorkingDirectory 校验失败：" + new_workdir)
    except Exception as exc:
        shutil.copy2(backup, DESKTOP_LNK)
        print("失败已还原备份：", exc)
        return 1

    print("OK：快捷方式已指向新 EXE，旧版本不再被启动。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
