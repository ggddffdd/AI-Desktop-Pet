# -*- coding: utf-8 -*-
"""v0.54.0 真机实测：network_diagnose 只读诊断链拿真实数据。

真调用 ping 默认网关 + 公共 IP、getaddrinfo 解析公共域名、可选 tracert/端口，
验证全链：
 1. 工具注册进只读清单、标为非副作用
 2. validate_checks 默认值与白名单行为
 3. 默认诊断（connectivity+dns）跑完，拿回每项 available 与证据
 4. 每项未测到都标 unavailable，不把「测不到」说成「正常」
 5. 目标写死：无论传什么，都不 ping 调用方指定的主机
 6. 全程只读，不改任何网络设置、不提权

用法：C:/Users/xyb/AppData/Local/Programs/Python/Python312/python.exe tools/e2e_v054_live.py
不需要管理员权限。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import ai_client, network_diag

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")


def main():
    names = {s["function"]["name"] for s in ai_client._READONLY_TOOLS}
    check("工具在只读清单", "network_diagnose" in names)
    check("工具非副作用", "network_diagnose" not in ai_client.SIDE_EFFECT_TOOLS)
    check("工具中文标签", ai_client.tool_label("network_diagnose") == "网络诊断")
    check("默认检查项", network_diag.validate_checks(None) == ["connectivity", "dns"])

    print("\n=== 真机诊断（默认：connectivity + dns）===")
    report = ai_client.run_readonly_tool("network_diagnose", {})
    print("报告：", report)
    print("==========================================\n")

    check("返回 checks 字段", report.get("checks") == ["connectivity", "dns"])
    conn = report.get("connectivity", {})
    check("网关字段存在", "gateway" in conn and "gateway_ping" in conn,
          "gateway=%s" % conn.get("gateway"))
    check("公共 IP ping 字段存在", "public_ping" in conn)
    gp = conn.get("gateway_ping", {})
    pp = conn.get("public_ping", {})
    # 每项要么 available=True 带判定，要么 available=False 带原因，绝不含糊。
    def well_formed(item):
        return isinstance(item, dict) and (
            (item.get("available") is True and "reachable" in item)
            or (item.get("available") is False and bool(item.get("reason")))
        )
    check("网关 ping 结果结构完整", well_formed(gp), str(gp))
    check("公共 IP ping 结果结构完整", well_formed(pp), str(pp))
    dns = report.get("dns", {}).get("resolve", {})
    check("DNS 结果结构完整", well_formed(dns) or dns.get("available") is True,
          str(dns))
    check("evidence 非空", bool(report.get("evidence")))
    check("note 声明只读与未测到处理", "只读" in report.get("note", ""))

    # 目标写死：传 host 参数应被白名单拒绝（模型无法指定打谁）。
    try:
        network_diag.validate_checks(["connectivity", "203.0.113.1"])
        check("拒绝任意主机目标", False)
    except ValueError:
        check("拒绝任意主机目标", True)

    # 可选诊断项（端口）真读一次，验证不抛异常、结构完整。
    ports_report = ai_client.run_readonly_tool(
        "network_diagnose", {"checks": ["ports"]}
    )
    ports = ports_report.get("ports", {}).get("listening", {})
    check("端口诊断结构完整",
          ports.get("available") is True and isinstance(ports.get("listening"), list)
          or ports.get("available") is False and bool(ports.get("reason")),
          str(ports)[:200])

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\nRESULT {passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
