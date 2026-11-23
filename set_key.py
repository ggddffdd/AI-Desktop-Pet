"""换 DeepSeek API Key。

Key 用 Windows DPAPI 加密后存到 %LOCALAPPDATA%\\AI-Desktop-Pet\\key.dat，
只有当前 Windows 账户能解开，不会以明文躺在项目里。

用法：
    python set_key.py            # 交互输入（不回显）
    python set_key.py sk-xxxx    # 直接给
"""
import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app import config as cfg


def main():
    if len(sys.argv) > 1:
        key = " ".join(sys.argv[1:]).strip()
    else:
        key = getpass.getpass("粘贴 DeepSeek API Key（输入不回显，回车确认）：").strip()

    if not key:
        print("没输入内容，已取消。")
        return 1
    if not key.startswith("sk-"):
        print("提示：这个值不是 sk- 开头，仍会写入。")

    path = cfg.save_protected_key(key)
    back = cfg._read_protected_key()
    print(f"已加密保存：{path}")
    print(f"回读校验：{'通过' if back == key else '失败'}（长度 {len(back)}）")
    if back == key:
        print("重启桌宠即可生效。")
    return 0 if back == key else 1


if __name__ == "__main__":
    raise SystemExit(main())
