"""Opt-in Explorer file context menu for "交给小伴".

The entry is created under HKEY_CURRENT_USER only, so it needs no elevation and
can be removed by the same setting. It forwards the selected file to the
existing single-instance ``--file`` IPC path; it never executes file contents.
"""
import os
import sys
import winreg

KEY_PATH = r"Software\Classes\*\shell\XiaobanAIDesktopPet"
DISPLAY_NAME = "交给小伴"


def _root():
    return winreg.HKEY_CURRENT_USER


def _launcher():
    if getattr(sys, "frozen", False):
        return sys.executable
    # pythonw.exe avoids a console flash when Explorer starts the pet.
    candidate = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return candidate if os.path.isfile(candidate) else sys.executable


def _command():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --file "%1"'
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    main_py = os.path.join(root, "main.py")
    return f'"{_launcher()}" "{main_py}" --file "%1"'


def _delete_tree(path):
    """Delete our registry key and any child keys, if present."""
    try:
        with winreg.OpenKey(_root(), path, 0, winreg.KEY_ALL_ACCESS) as key:
            children = []
            index = 0
            while True:
                try:
                    children.append(winreg.EnumKey(key, index))
                    index += 1
                except OSError:
                    break
    except FileNotFoundError:
        return
    for child in children:
        _delete_tree(path + "\\" + child)
    try:
        winreg.DeleteKey(_root(), path)
    except FileNotFoundError:
        pass


def is_enabled():
    try:
        with winreg.OpenKey(_root(), KEY_PATH) as key:
            value, _kind = winreg.QueryValueEx(key, "")
        return bool(str(value).strip())
    except (FileNotFoundError, OSError):
        return False


def enable():
    main_py = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py"
    )
    if not getattr(sys, "frozen", False) and not os.path.isfile(main_py):
        return False, "找不到 main.py，无法注册 Explorer 菜单。"
    try:
        with winreg.CreateKeyEx(_root(), KEY_PATH, 0, winreg.KEY_WRITE) as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, DISPLAY_NAME)
            winreg.SetValueEx(key, "Icon", 0, winreg.REG_SZ, _launcher())
            with winreg.CreateKeyEx(key, "command", 0, winreg.KEY_WRITE) as command:
                winreg.SetValueEx(command, "", 0, winreg.REG_SZ, _command())
    except OSError as exc:
        return False, f"注册 Explorer 右键菜单失败：{exc}"
    return True, "已注册 Explorer 右键菜单“交给小伴”。Windows 11 可能在“显示更多选项”中显示。"


def disable():
    try:
        _delete_tree(KEY_PATH)
    except OSError as exc:
        return False, f"移除 Explorer 右键菜单失败：{exc}"
    return True, "已移除 Explorer 右键菜单“交给小伴”。"


def status_text():
    return f"已注册（{KEY_PATH}）" if is_enabled() else "未注册"
