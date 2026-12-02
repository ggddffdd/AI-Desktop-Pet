"""包内验证 v1.0.0 说话气泡逻辑进了 EXE。

判据全部从包内 PYZ 真 import / 读字节码，不查源码文件——确认打包进去的字节码
就是新版逻辑，而不是"源码改了但包没重打"。

判据：
1. 四个新模块都能从包内（PYZ）加载，且 __file__ 指向 <pyz>
2. idle_gate 里真的调了 GetLastInputInfo / GetTickCount64（不是空壳）
3. idle_gate 的 evaluate 常量含三条 reason（fullscreen / quiet_hours / busy）
4. in_quiet_hours 处理跨零点（字节码含 1440 相关常量与比较）
5. bubble_hints 四个 provider 都在，且 MAX_TEXT_CHARS 是 60
6. bubble_scheduler 的 DEFAULTS 默认关、小时配额 1
7. BubbleScheduler 有 gate / pick_hint / check_once 三件套
8. speech_bubble 的 SpeechBubble 有不抢焦点属性与 follow/clicked
9. 包内 config.DEFAULTS 含 bubble 段且 enabled 为 False
10. 包内真实跑一次：打开气泡 → 闸门放行 → 挑到话 → 窗口显示出正确尺寸
"""
from __future__ import annotations

import importlib
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tools._pyz_loader import PyzFinder, extract_pyz  # noqa: E402

EXE = os.path.join("dist", "AI-Desktop-Pet", "AI-Desktop-Pet.exe")
checks: list[tuple[str, bool, str]] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    checks.append((label, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f" | {detail}" if detail else ""))


def iter_code(code):
    yield code
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            yield from iter_code(const)


def find_method(cls, name):
    raw = cls.__dict__.get(name)
    if isinstance(raw, (staticmethod, classmethod)):
        raw = raw.__func__
    return raw


def names_and_consts(func):
    names, consts = set(), []
    for c in iter_code(func.__code__):
        names.update(c.co_names)
        consts.extend(x for x in c.co_consts if isinstance(x, str))
    return names, consts


def flat_consts(func):
    """展开所有常量，**包括元组里的**。

    CPython 会把 `return False, "fullscreen"` 整句折叠成一个元组常量放进 co_consts，
    只扫裸字符串会漏掉（v0.94 在字典字面量上踩过同一个坑）。这里递归展开元组/列表，
    并保留原始类型——`1440` 是 int，按字符串过滤也会漏。
    """
    out = []

    def push(value):
        if isinstance(value, types.CodeType):
            return
        if isinstance(value, (tuple, list, set, frozenset)):
            for item in value:
                push(item)
            return
        if isinstance(value, dict):
            for key, item in value.items():
                push(key)
                push(item)
            return
        out.append(value)

    for c in iter_code(func.__code__):
        for const in c.co_consts:
            push(const)
    return out


def main() -> int:
    if not os.path.exists(EXE):
        print(f"找不到 EXE：{EXE}")
        return 2

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PyInstaller.archive.readers import ZlibArchiveReader

    pyz = extract_pyz(EXE)
    reader = ZlibArchiveReader(pyz)
    sys.meta_path.insert(0, PyzFinder(reader))

    # ---- 1. 四个模块都在包里 ----
    modules = {}
    for name in ("app.idle_gate", "app.bubble_hints", "app.bubble_scheduler", "app.speech_bubble"):
        try:
            mod = importlib.import_module(name)
            modules[name] = mod
            check(f"{name} 来自包内", "<pyz>" in (mod.__file__ or ""), mod.__file__ or "")
        except Exception as exc:  # noqa: BLE001
            check(f"{name} 可导入", False, f"{type(exc).__name__}: {exc}")
            modules[name] = None

    gate_mod = modules.get("app.idle_gate")
    hints_mod = modules.get("app.bubble_hints")
    sched_mod = modules.get("app.bubble_scheduler")
    bubble_mod = modules.get("app.speech_bubble")

    # ---- 2. 空闲秒数真的走 Win32 ----
    if gate_mod is not None:
        reader_fn = gate_mod.read_idle_seconds
        names, _consts = names_and_consts(reader_fn)
        check(
            "read_idle_seconds 调 GetLastInputInfo",
            "GetLastInputInfo" in names,
            str(sorted(n for n in names if "Get" in n)),
        )
        check("read_idle_seconds 调 GetTickCount64", "GetTickCount64" in names)
        # 真跑一次：Windows 上应能读到数值（不测太死，只要求"不报错且非负或 None"）
        try:
            idle = reader_fn()
            check(
                "read_idle_seconds 实际可调用",
                idle is None or idle >= 0,
                f"返回值={idle}",
            )
        except Exception as exc:  # noqa: BLE001
            check("read_idle_seconds 实际可调用", False, f"{type(exc).__name__}: {exc}")

        # ---- 3. evaluate 四条 reason（常量会折叠成元组，用 flat_consts 展开）----
        evaluate = find_method(gate_mod.IdleGate, "evaluate")
        consts = flat_consts(evaluate)
        for reason in ("fullscreen", "quiet_hours", "idle_unknown", "busy", "idle"):
            check(f"evaluate 产出 reason={reason}", reason in consts, f"consts={consts}")

        # ---- 4. 跨零点静默 ----
        consts = flat_consts(gate_mod.in_quiet_hours)
        check(
            "in_quiet_hours 处理跨零点（1440 进制）",
            1440 in consts,
            f"consts={consts}",
        )
        # 真跑：23:30 与 07:00 都算静默，12:00 不算
        try:
            quiet_2330 = gate_mod.in_quiet_hours(23 * 60 + 30, "23:00", "08:00")
            quiet_0700 = gate_mod.in_quiet_hours(7 * 60, "23:00", "08:00")
            quiet_1200 = gate_mod.in_quiet_hours(12 * 60, "23:00", "08:00")
            check(
                "包内夜间静默真跑正确",
                quiet_2330 and quiet_0700 and not quiet_1200,
                f"23:30={quiet_2330} 07:00={quiet_0700} 12:00={quiet_1200}",
            )
        except Exception as exc:  # noqa: BLE001
            check("包内夜间静默真跑正确", False, f"{type(exc).__name__}: {exc}")

    # ---- 5. 四种内容源 ----
    if hints_mod is not None:
        for fn in ("system_status_hint", "time_greeting_hint", "news_hint", "ai_suggestion_hint"):
            check(f"bubble_hints 有 {fn}", hasattr(hints_mod, fn))
        check(
            "MAX_TEXT_CHARS 为 60",
            getattr(hints_mod, "MAX_TEXT_CHARS", None) == 60,
            f"值={getattr(hints_mod, 'MAX_TEXT_CHARS', None)}",
        )
        # 真跑裁剪：超长必须 <= 上界
        try:
            clipped = hints_mod._clip("字" * 200)
            check(
                "包内 _clip 不超过上界",
                len(clipped) <= hints_mod.MAX_TEXT_CHARS,
                f"长度={len(clipped)}",
            )
        except Exception as exc:  # noqa: BLE001
            check("包内 _clip 不超过上界", False, f"{type(exc).__name__}: {exc}")

    # ---- 6. 调度器默认值 ----
    if sched_mod is not None:
        defaults = getattr(sched_mod, "DEFAULTS", {})
        check("调度器默认关闭", defaults.get("enabled") is False, f"enabled={defaults.get('enabled')}")
        check("小时配额默认 1", defaults.get("hourly_limit") == 1, f"值={defaults.get('hourly_limit')}")
        check("默认空闲 600 秒", defaults.get("idle_seconds") == 600)
        check("默认夜间 23:00-08:00",
              defaults.get("quiet_start") == "23:00" and defaults.get("quiet_end") == "08:00")
        for fn in ("gate", "pick_hint", "check_once", "set_quiet", "apply_config"):
            check(f"BubbleScheduler 有 {fn}", find_method(sched_mod.BubbleScheduler, fn) is not None)

    # ---- 7. 气泡窗口属性 ----
    if bubble_mod is not None:
        cls = getattr(bubble_mod, "SpeechBubble", None)
        check("有 SpeechBubble 类", cls is not None)
        if cls is not None:
            for fn in ("show_hint", "follow", "dismiss"):
                check(f"SpeechBubble 有 {fn}", find_method(cls, fn) is not None)
            names, _consts = names_and_consts(find_method(cls, "__init__"))
            check(
                "气泡不抢焦点（WA_ShowWithoutActivating）",
                "WA_ShowWithoutActivating" in names,
                str(sorted(n for n in names if n.startswith("WA_"))),
            )
            check(
                "气泡不接受焦点（WindowDoesNotAcceptFocus）",
                "WindowDoesNotAcceptFocus" in names,
            )

    # ---- 8. 包内 config 默认段 ----
    try:
        config_mod = importlib.import_module("app.config")
        bubble_cfg = (config_mod.DEFAULTS or {}).get("bubble")
        check("包内 config 有 bubble 段", isinstance(bubble_cfg, dict))
        if isinstance(bubble_cfg, dict):
            check("包内 bubble.enabled 默认 False", bubble_cfg.get("enabled") is False)
            check(
                "包内 bubble.sources 四源齐全",
                bubble_cfg.get("sources") == ["system", "greeting", "news", "ai"],
                str(bubble_cfg.get("sources")),
            )
            check("bubble 已进归一化名单", "bubble" in config_mod._SECTION_KEYS)
    except Exception as exc:  # noqa: BLE001
        check("包内 config 可导入", False, f"{type(exc).__name__}: {exc}")

    # ---- 9. 端到端真跑一次（不联网、不调模型）----
    if sched_mod is not None and bubble_mod is not None and gate_mod is not None:
        try:
            from PySide6.QtCore import QRect
            from PySide6.QtWidgets import QApplication

            app = QApplication.instance() or QApplication([])
            app.setQuitOnLastWindowClosed(False)

            class _Settings:
                def __init__(self):
                    self.data = {}

                def value(self, key, default=None):
                    return self.data.get(key, default)

                def setValue(self, key, value):
                    self.data[key] = value

                def remove(self, key):
                    self.data.pop(key, None)

            cfg = {"bubble": {"enabled": True, "hourly_limit": 5, "kind_cooldown_minutes": 0}}
            gate = gate_mod.IdleGate(idle_reader=lambda: 9999, config=cfg)
            sched = sched_mod.BubbleScheduler(cfg, idle_gate=gate, settings=_Settings())
            allowed, reason = sched.gate()
            check("包内闸门放行（空闲足够）", allowed and reason == "ok", f"{allowed}/{reason}")

            hint, pick_reason = sched.pick_hint()
            check(
                "包内能挑出一条话",
                hint is not None,
                f"{pick_reason} | {getattr(hint, 'kind', None)}: {getattr(hint, 'text', '')}",
            )

            fired = []
            sched.hint_ready.connect(lambda text, action: fired.append(text))
            emitted = sched.check_once()
            check("check_once 会 emit 信号", emitted is not None and len(fired) == 1, f"emit={len(fired)}")

            bubble = bubble_mod.SpeechBubble()
            shown = bubble.show_hint(QRect(500, 500, 136, 136), emitted.text, emitted.action)
            check(
                "气泡真显示且尺寸合理",
                shown and bubble.is_showing() and 40 <= bubble.height() <= 120,
                f"{bubble.width()}x{bubble.height()}",
            )
            bubble.dismiss()
            sched.stop()
        except Exception as exc:  # noqa: BLE001
            check("包内端到端真跑", False, f"{type(exc).__name__}: {exc}")

    passed = sum(1 for _, ok, _ in checks if ok)
    total = len(checks)
    print("=" * 60)
    print(f"判据汇总：{passed}/{total} PASS")
    if passed != total:
        print("FAIL：包内逻辑与预期不符")
        return 1
    print("全通过：v1.0.0 说话气泡逻辑确实进了 EXE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
