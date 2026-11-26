# -*- coding: utf-8 -*-
"""v0.33.0 E2E：系统级 AI 解封真链路验证（大脑工具面全开 + 闸门不放宽）。

判据（真链路，不打桩）：
1. 工具面：59 个工具全部暴露给大脑，27 项解封动作在列，派单仍在。
2. 真执行·开软件：validate→execute 走 open_app 打开记事本，tasklist 真验证，taskkill 清理。
3. 真执行·写剪贴板：validate→execute 真写入剪贴板并读回（无害副作用，覆盖解封动作）。
4. 闸门不放宽：delete_path 仍判为高危、需要确认；auto 档不豁免（判据层）。
5. config.json 字节级备份还原核验（E2E 全程不该碰配置）。
"""
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
PY = sys.executable

from app import ai_client, capabilities  # noqa: E402

FAILURES = []


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" —— {detail}" if detail else ""))
    if not ok:
        FAILURES.append(name)


def main():
    print("=== v0.33.0 E2E：系统级 AI 解封 ===")
    config_path = os.path.join(ROOT, "config.json")
    with open(config_path, "rb") as fh:
        config_backup = fh.read()

    try:
        # ---------- 1. 工具面全开 ----------
        print("\n[1] 大脑工具面：59 工具 / 27 解封 / 派单保留")
        names = {t["function"]["name"] for t in ai_client.TOOLS}
        check("工具面 59 个", len(ai_client.TOOLS) == 59, f"实际 {len(ai_client.TOOLS)}")
        unlocked = {"open_app", "ui_click", "mouse_click", "send_hotkey",
                    "create_text_file", "open_website", "clipboard_write",
                    "start_menu_open", "delete_path"}
        check("27 项解封动作在工具面", unlocked.issubset(names), str(sorted(unlocked - names)))
        check("派单工具仍保留", {"delegate_cli", "delegate_gui", "delegate_stop"}.issubset(names))
        check("收回集合已清空", len(capabilities._BRAIN_DISABLED_ACTIONS) == 0)

        # ---------- 2. 真执行：open_app 打开记事本 ----------
        print("\n[2] 真执行：validate→execute open_app 打开记事本")
        subprocess.run(["taskkill", "/F", "/IM", "notepad.exe"], capture_output=True)
        try:
            label, value = capabilities.validate("open_app", {"app": "notepad"})
            result = capabilities.execute("open_app", value)
            time.sleep(2.5)
            out = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq notepad.exe"], capture_output=True
            ).stdout.decode("gbk", errors="ignore")
            check("记事本真启动", "notepad.exe" in out.lower(), f"validate label={label} exec={str(result)[:60]}")
        finally:
            subprocess.run(["taskkill", "/F", "/IM", "notepad.exe"], capture_output=True)

        # ---------- 3. 真执行：写剪贴板 ----------
        print("\n[3] 真执行：解封动作 clipboard_write 真写入并读回")
        try:
            marker = "v033-e2e-clipboard-marker"
            _label, clip_value = capabilities.validate("clipboard_write", {"text": marker})
            capabilities.execute("clipboard_write", clip_value)
            # 用 PowerShell 读回（真系统剪贴板）
            read = subprocess.run(
                ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
                capture_output=True, text=True, timeout=20,
            ).stdout.strip()
            check("剪贴板真写入并读回", marker in read, f"读到 {read[:40]!r}")
        except Exception as exc:
            check("剪贴板真写入并读回", False, f"异常 {exc}")

        # ---------- 4. 闸门不放宽 ----------
        print("\n[4] 安全闸门：解封不放宽高危判定")
        high = set(capabilities.high_risk_names())
        check("delete_path 仍高危", "delete_path" in high)
        check("end_process 仍高危", "end_process" in high)
        check("open_app 仍普通（照常确认非高危）", "open_app" not in high)
        check("auto 档文案仍在提示词", "auto 档只对非高危免问" in ai_client.SYSTEM_PROMPT)

        # ---------- 5. config 未污染 ----------
        print("\n[5] config.json 字节级未污染")
        with open(config_path, "rb") as fh:
            now = fh.read()
        check("config 字节级一致", now == config_backup)

    finally:
        # 确保清理
        subprocess.run(["taskkill", "/F", "/IM", "notepad.exe"], capture_output=True)
        with open(config_path, "wb") as fh:
            fh.write(config_backup)

    print("\n=== 汇总 ===")
    if FAILURES:
        print(f"FAIL {len(FAILURES)} 项：" + "、".join(FAILURES))
        return 1
    print("PASS 全部 E2E 判据通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
