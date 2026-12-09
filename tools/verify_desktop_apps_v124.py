"""v1.0.24 包内验证：桌面快捷方式全纳入候选真从包内字节码加载并真调用。

照抄 v1.0.23 的 PYZ 方式：不能靠 sys.path（本机其他 app 包会抢先），
必须用 _pyz_loader 从 EXE 里抽 PYZ、装 PyzFinder，再 importlib 真导入。
"""
import importlib
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXE = ROOT / "dist" / "AI-Desktop-Pet" / "AI-Desktop-Pet.exe"
sys.path.insert(0, str(ROOT / "tools"))

import _pyz_loader  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(("  [OK] " if cond else "  [FAIL] ") + name + ((" — " + detail) if detail else ""))
    if not cond:
        failures.append(name)


def main():
    assert EXE.exists(), "包内 EXE 不存在，先打包"
    tmp = tempfile.mkdtemp(prefix="verify_desktop_apps_v124_")
    os.environ["PET_JOURNAL_DIR"] = tmp

    from PyInstaller.archive.readers import ZlibArchiveReader
    pyz_path = _pyz_loader.extract_pyz(str(EXE))
    sys.meta_path.insert(0, _pyz_loader.PyzFinder(ZlibArchiveReader(pyz_path)))

    print("=== 包内 agent_scanner 桌面候选逻辑 ===")
    sc = importlib.import_module("app.agent_scanner")
    check("agent_scanner 来自 PYZ", "pyz" in str(sc.__file__).lower(), str(sc.__file__))
    check("GUI 上限独立于 CLI 60", sc.MAX_GUI_CANDIDATES > sc.MAX_CANDIDATES,
          f"gui={sc.MAX_GUI_CANDIDATES}, cli={sc.MAX_CANDIDATES}")

    # 真机候选：包内真扫桌面/开始菜单，验证非 AI 软件进来了、危险项没进来。
    hits = sc.collect_gui_candidates()
    check("真机候选非空", len(hits) > 10, f"{len(hits)} 个")
    names = {c["name"].lower() for c in hits}
    probes = ("google chrome", "obsidian", "飞书", "微信", "剪映专业版", "wps office")
    hit_probes = [p for p in probes if p in names]
    check("非 AI 主流软件进候选", bool(hit_probes), str(hit_probes))

    app_discovery = importlib.import_module("app.app_discovery")
    danger = [c["name"] for c in hits if app_discovery.is_dangerous_app(c["name"])]
    check("危险宿主未进候选", not danger, str(danger[:5]))
    noise = [c["name"] for c in hits if sc.is_noise(c["name"])]
    check("噪声未进候选", not noise, str(noise[:5]))

    print("=== 包内端到端纠错（真实候选）===")
    voice = importlib.import_module("app.voice")
    got = voice.correct_asr_app_names("打开质朴青言", candidates=[c["name"] for c in hits])
    check("同音误听纠到真实软件", got == "打开智谱清言", repr(got))
    got2 = voice.correct_asr_app_names("打开文件管理器", candidates=[c["name"] for c in hits])
    check("普通指令不误纠", got2 == "打开文件管理器", repr(got2))

    print("=" * 60)
    if failures:
        print("FAIL (%d): %s" % (len(failures), ", ".join(failures)))
        return 1
    print("ALL OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
