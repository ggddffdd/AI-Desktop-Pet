# -*- coding: utf-8 -*-
"""v0.49.0 人工亲测：真的走一次「管理员身份启动」。

这一步只能由本人在电脑前完成——Windows 的管理员授权窗口显示在受保护的桌面上，
任何脚本都点不了（这正是它的安全意义）。自动验证见 tools/e2e_v049.py。

做法：直接运行本文件 → Windows 弹出「用户账户控制」窗口 → 点「是」→
     程序刷新 DNS 解析缓存并打印结果，然后自己退出。
  点「否」同样会打印一行「授权被拒」，这是预期行为，不是出错。

刷新 DNS 解析缓存只清掉本机缓存的域名解析记录（随后按需重新解析），没有其他影响。

用法：python tools\\e2e_v049_live.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import elevation  # noqa: E402


def main():
    print("小伴提权通道亲测：马上会弹出 Windows 的管理员授权窗口，请点「是」。")
    print("（想测「被拒绝」就点「否」。）")
    try:
        result = elevation.run_elevated("flush_dns")
    except elevation.ElevationCancelled as exc:
        print(f"授权被拒：{exc}。命令没有执行——这是预期行为。")
        return 2
    except elevation.ElevationError as exc:
        print(f"提权通道出错：{exc}")
        return 1
    print("是否以管理员权限执行：", result.get("elevated"))
    for step in result.get("steps", []):
        print(f"  {step.get('command')}  返回码 {step.get('returncode')}  {step.get('output')}")
    if result.get("ok"):
        print("结果：成功。刷新 DNS 已在管理员权限下执行。")
        return 0
    print("结果：命令没有成功，原因见上。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
