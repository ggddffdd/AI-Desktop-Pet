"""包内验证 v1.0.1 改动是否进了 EXE。

判据分两类，都有明确的产品边界：

**A. 必须进包（影响用户手里的行为）**
- `app/brain/hollow_promise.py` 的假完成词表补丁：这是 v1.0.1 修的真实缺陷，
  用户在 EXE 里说的话必须走到新判据；
- `ChatWorker._call_model` 挂钩：抽它为了让录制回放不是死代码，同时它也是
  生产路径的模型调用出口，必须在包里且行为不变。

**B. 不该进包（纯开发期工具）**
- `app/eval_suite.py` / `app/eval_runner.py`：只被 `tools/` 和 `tests/` 引用，
  没有任何产品代码 import 它们，评测是开发期动作，不该占发布包体积。
  因此这里**反向验证**——它们不该出现在 PYZ 里。若哪天有人误加进
  hiddenimports，这条会红。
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

# 纯开发期模块：不该出现在发布包里
DEV_ONLY = ("app.eval_suite", "app.eval_runner")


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


def flat_consts(func):
    """展开所有常量（含元组/列表/字典里的，v0.94 与 v1.0.0 都踩过这个坑）。"""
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

    # ---- A1. 假完成词表补丁进了包（真实用户缺陷修复）----
    try:
        hp = importlib.import_module("app.brain.hollow_promise")
        check("hollow_promise 来自包内", "<pyz>" in (hp.__file__ or ""), hp.__file__ or "")
        check("包内含 v1.0.1 新增词表 V101", "_FALSE_DONE_WORDS_V101" in hp.__dict__)
        missed = [
            t for t in ("已帮你清理干净了", "都清理好了", "已经处理完了", "已经关掉了")
            if not hp._looks_like_false_completion(t)
        ]
        check("「已帮你清理干净了」等判为假完成", not missed, f"仍漏报={missed}")
        check("如实否认不误判", not hp._looks_like_false_completion("我没有发起任何操作"))
        # 原表仍生效（不能为了补新词把旧词弄丢）
        check("原词表仍生效（已删除/已保存）",
              hp._looks_like_false_completion("已删除文件")
              and hp._looks_like_false_completion("已保存配置"))
    except Exception as exc:  # noqa: BLE001
        check("假完成词表检查", False, f"{type(exc).__name__}: {exc}")

    # ---- A2. _call_model 挂钩在包里，且两分支行为齐全 ----
    try:
        ai = importlib.import_module("app.ai_client")
        hook = find_method(ai.ChatWorker, "_call_model")
        check("ChatWorker 有 _call_model 挂钩", hook is not None)
        if hook is not None:
            names = set()
            for c in iter_code(hook.__code__):
                names.update(c.co_names)
            check(
                "_call_model 走 stream/非 stream 两分支",
                "call_api_stream" in names and "call_api" in names,
                str(sorted(n for n in names if "call_api" in n)),
            )
            check(
                "_call_model 支持 include_tools（收尾不带工具）",
                "include_tools" in names or "include_tools" in hook.__code__.co_varnames,
            )
            # 主循环真的走挂钩，而不是还在直调全局函数
            run_fn = find_method(ai.ChatWorker, "run")
            run_names = set()
            for c in iter_code(run_fn.__code__):
                run_names.update(c.co_names)
            check(
                "主循环改用 _call_model（不再直调 call_api）",
                "_call_model" in run_names,
                str(sorted(n for n in run_names if "call" in n)),
            )
    except Exception as exc:  # noqa: BLE001
        check("_call_model 挂钩检查", False, f"{type(exc).__name__}: {exc}")

    # ---- B. 纯开发期模块不该进包 ----
    for name in DEV_ONLY:
        present = name in getattr(reader, "toc", {})
        check(f"{name} 不在发布包里（纯开发期工具）", not present,
              "不该占发布包体积" if present else "")

    # ---- C. 版本号解析（跨版本对比靠它，从源码树跑）----
    # 判据写成「不早于 v1.0.1」而不是「等于 v1.0.1」：这个脚本验的是
    # v1.0.1 的修复还在不在，后续版本升到 v1.0.2 不代表它退化了。
    # 把版本号固定成某一版，每升一版就会假报一次，久了就没人看了。
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        text = open(os.path.join(root, "CHANGELOG.md"), "r", encoding="utf-8").read()
        first = next(
            (ln for ln in text.splitlines() if ln.startswith("## v")), ""
        )
        version = first.split("v", 1)[1].split(" ")[0] if "v" in first else ""

        def _tuple(ver):
            parts = []
            for chunk in ver.split("."):
                digits = "".join(ch for ch in chunk if ch.isdigit())
                parts.append(int(digits) if digits else 0)
            return tuple(parts + [0] * (3 - len(parts)))

        check(
            "CHANGELOG 顶部版本不早于 v1.0.1",
            bool(version) and _tuple(version) >= _tuple("1.0.1"),
            f"实际 {version!r}｜{first.strip()}",
        )
    except Exception as exc:  # noqa: BLE001
        check("CHANGELOG 版本检查", False, f"{type(exc).__name__}: {exc}")

    # ---- 汇总 ----
    passed = sum(1 for _, ok, _ in checks if ok)
    total = len(checks)
    print("=" * 60)
    print(f"判据汇总：{passed}/{total} PASS")
    if passed == total:
        print("全通过：v1.0.1 修复已进包，评测工具未污染发布包")
        return 0
    print("未通过项：")
    for label, ok, detail in checks:
        if not ok:
            print(f"  - {label} | {detail}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
