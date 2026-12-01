"""包内验证 v0.95.0 工具路由裁剪补全进了 EXE。

判据：
1. app.brain.tool_routes 从包内（PYZ）加载
2. _CORE 含项目记忆工具 list_projects/remember_project
3. _DOMAINS[browser] 含 bsk_session_start/stop
4. _DOMAINS[system] 含 11 个故障诊断工具
5. 穷尽核对：TOOLS 里每个工具都在 _CORE 或某 _DOMAINS 里（0 遗漏）
"""
from __future__ import annotations

import importlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tools._pyz_loader import PyzFinder, extract_pyz  # noqa: E402

EXE = os.path.join("dist", "AI-Desktop-Pet", "AI-Desktop-Pet.exe")
checks: list[tuple[str, bool, str]] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    checks.append((label, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f" | {detail}" if detail else ""))


def main() -> int:
    if not os.path.exists(EXE):
        print(f"找不到 EXE：{EXE}")
        return 2

    from PyInstaller.archive.readers import ZlibArchiveReader
    pyz = extract_pyz(EXE)
    reader = ZlibArchiveReader(pyz)
    sys.meta_path.insert(0, PyzFinder(reader))

    print("\n== 0. 模块来源 ==")
    routes = importlib.import_module("app.brain.tool_routes")
    prompts = importlib.import_module("app.brain.prompts")
    check("app.brain.tool_routes 来自包内", "<pyz>" in (routes.__file__ or ""), routes.__file__ or "")
    check("app.brain.prompts 来自包内", "<pyz>" in (prompts.__file__ or ""), prompts.__file__ or "")

    core = set(routes._CORE)
    domains = routes._DOMAINS

    print("\n== 1. 项目记忆归入 _CORE ==")
    for name in ("list_projects", "remember_project"):
        check(f"_CORE 含 {name}", name in core)

    print("\n== 2. 会话生命周期归入 browser ==")
    for name in ("bsk_session_start", "bsk_session_stop"):
        check(f"browser 含 {name}", name in set(domains.get("browser", ())))

    print("\n== 3. 故障诊断归入 system ==")
    diag = (
        "analyze_blue_screen", "get_boot_time_report", "get_device_driver_status",
        "get_power_plan_report", "get_recent_fault_events", "get_service_status",
        "get_startup_entries", "get_top_processes", "scan_temp_cleanup",
        "set_volume", "view_hosts",
    )
    sys_set = set(domains.get("system", ()))
    for name in diag:
        check(f"system 含 {name}", name in sys_set)

    print("\n== 4. 穷尽核对：全部工具都有归属 ==")
    all_names = {(t.get("function") or {}).get("name", "") for t in prompts.TOOLS}
    routed = set(core)
    for names in domains.values():
        routed |= set(names)
    uncovered = all_names - routed
    check("TOOLS 全部工具已归类（0 遗漏）", not uncovered,
          f"遗漏={sorted(uncovered)}" if uncovered else f"共 {len(all_names)} 个工具")
    phantom = routed - all_names
    check("无编造工具名", not phantom, f"虚构={sorted(phantom)}" if phantom else "")

    passed = sum(1 for _, ok, _ in checks if ok)
    print("\n" + "=" * 60)
    print(f"结果：{passed}/{len(checks)} 通过")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
