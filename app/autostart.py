"""开机自启：写注册表 HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run。
只作用于当前用户，卸载时可以干净移除。
"""
import sys
import os

APP_NAME = "AI-Desktop-Pet"

try:
    import winreg
    _WIN = True
except ImportError:
    _WIN = False

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _startup_command():
    """生成开机启动命令：打包后用 exe，源码运行则用 pythonw 隐藏控制台。"""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.exists(pythonw):
        pythonw = sys.executable
    main_py = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
    return f'"{pythonw}" "{main_py}"'


def is_enabled():
    if not _WIN:
        return False
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY)
        value, _ = winreg.QueryValueEx(key, APP_NAME)
        winreg.CloseKey(key)
        return bool(value)
    except FileNotFoundError:
        return False
    except Exception:
        return False


def enable():
    if not _WIN:
        return False, "仅支持 Windows"
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_WRITE)
        winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, _startup_command())
        winreg.CloseKey(key)
        return True, "已开启开机自启"
    except Exception as e:
        return False, str(e)


def disable():
    if not _WIN:
        return False, "仅支持 Windows"
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_WRITE)
        winreg.DeleteValue(key, APP_NAME)
        winreg.CloseKey(key)
        return True, "已关闭开机自启"
    except FileNotFoundError:
        return True, "本来就没开启"
    except Exception as e:
        return False, str(e)
