# -*- coding: utf-8 -*-
"""v0.22.0 E2E：open_app 任意应用真机验证（真发现、真启动、真清理）。

判据（全部真链路，不打桩）：
1. 真发现：本机真实安装的微信/Chrome/记事本能按名字解析；不存在的如实 None。
2. 真启动·内置：validate→revalidate→execute 打记事本，tasklist 验证进程，taskkill 清理。
3. 真启动·发现层+os.startfile：在公共桌面造真实 .lnk（指向 notepad.exe），
   按名字走完整 validate→revalidate→execute 链路，验证 notepad 真起来，最后
   删除 .lnk + taskkill 清理，桌面不留痕。
4. config.json 字节级备份还原核验（E2E 全程不该碰配置）。
"""
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
PY = sys.executable

from app import actions, app_discovery  # noqa: E402

FAILURES = []


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" —— {detail}" if detail else ""))
    if not ok:
        FAILURES.append(name)


def running_images():
    out = subprocess.run(
        ["tasklist", "/FO", "CSV", "/NH"], capture_output=True
    ).stdout.decode("gbk", errors="ignore").lower()
    return out


def kill_notepad():
    subprocess.run(["taskkill", "/F", "/IM", "notepad.exe"], capture_output=True)


def make_lnk(directory, lnk_name, target):
    """用真实 Shell COM 造快捷方式（E2E 临时数据，跑完删除）。"""
    import pythoncom
    import win32com.client
    pythoncom.CoInitialize()
    shell = win32com.client.Dispatch("WScript.Shell")
    path = os.path.join(directory, lnk_name)
    shortcut = shell.CreateShortCut(path)
    shortcut.Targetpath = target
    shortcut.Save()
    return path


def main():
    print("=== v0.22.0 E2E：open_app 任意应用 ===")
    config_path = os.path.join(ROOT, "config.json")
    with open(config_path, "rb") as fh:
        config_backup = fh.read()

    try:
        # ---------- 1. 真发现（只读） ----------
        print("\n[1] 真发现：本机真实安装应用按名字解析")
        wechat = app_discovery.find_app("微信")
        check("微信能按中文名发现", bool(wechat) and os.path.exists(wechat[1]), str(wechat))
        chrome = app_discovery.find_app("chrome")
        check("Chrome 能按英文名发现", bool(chrome) and os.path.exists(chrome[1]), str(chrome))
        check("不存在的应用如实返回 None", app_discovery.find_app("不存在的软件xyz_e2e") is None)

        # ---------- 2. 真启动·内置四件套 ----------
        print("\n[2] 真启动·内置：记事本完整链路")
        kill_notepad()
        time.sleep(1.0)
        label, value = actions.validate("open_app", {"app": "notepad"})
        label2, value2 = actions.revalidate("open_app", value)
        check("内置记事本 revalidate 通过", value2 == "notepad", label2)
        actions.execute("open_app", value)
        time.sleep(2.0)
        check("记事本进程真实出现", "notepad.exe" in running_images())
        kill_notepad()
        time.sleep(1.0)
        check("记事本进程已清理", "notepad.exe" not in running_images())

        # ---------- 3. 真启动·发现层 + os.startfile(.lnk) ----------
        print("\n[3] 真启动·发现层：公共桌面临时快捷方式")
        # 公共桌面写 .lnk 需管理员权限；用用户桌面（跑完删除，不留痕）。
        user_desktop = os.path.join(os.path.expanduser("~"), "Desktop")
        lnk_path = make_lnk(user_desktop, "e2e发现测试目标.lnk",
                            r"C:\Windows\System32\notepad.exe")
        try:
            app_discovery.refresh()
            found = app_discovery.find_app("e2e发现测试目标")
            check("桌面快捷方式被真实发现",
                  bool(found) and os.path.normcase(found[1]) == os.path.normcase(lnk_path),
                  str(found))
            kill_notepad()
            time.sleep(1.0)
            label, value = actions.validate("open_app", {"app": "e2e发现测试目标"})
            label2, value2 = actions.revalidate("open_app", value)
            check("发现层应用 revalidate 通过", value2 == "e2e发现测试目标", label2)
            result = actions.execute("open_app", value)
            check("执行回执如实报已启动", result == "已启动e2e发现测试目标。", result)
            time.sleep(2.5)
            check("快捷方式目标进程真实出现", "notepad.exe" in running_images())
        finally:
            kill_notepad()
            if os.path.exists(lnk_path):
                os.remove(lnk_path)
            app_discovery.refresh()
        time.sleep(1.0)
        check("临时进程已清理且桌面快捷方式已删除",
              "notepad.exe" not in running_images() and not os.path.exists(lnk_path))

        # ---------- 4. 内置中文别名真链路 ----------
        print("\n[4] 内置中文别名：计算器")
        label, value = actions.validate("open_app", {"app": "计算器"})
        check("「计算器」直连内置 calculator", value == "calculator", label)

        # ---------- 5. config 字节级还原核验 ----------
        print("\n[5] config.json 未被污染")
        with open(config_path, "rb") as fh:
            check("config.json 字节级一致", fh.read() == config_backup)
    finally:
        with open(config_path, "wb") as fh:
            fh.write(config_backup)

    print("\n=== E2E 汇总 ===")
    if FAILURES:
        for name in FAILURES:
            print(f"FAIL  {name}")
        return 1
    print("PASS  全部真链路判据通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
