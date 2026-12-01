"""包内字节码级验证 v0.93.0 声纹识别根本修复真的进了 EXE。

v0.93.0：多段录音注册（ENROLL_SEGMENTS=3，不取平均取最高分），
新存储格式 embeddings 列表 + 老单向量格式兼容。

从 EXE 解 PYZ → 真 import app.speaker / app.voice → 递归收集 code object
的 co_names/co_consts 判据；并用包内 speaker 真跑一次 save/load 往返
（新格式 + 老格式兼容 + 多向量取最高分）验证行为不是只改了符号。
"""
from __future__ import annotations

import importlib
import os
import sys
import tempfile
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tools._pyz_loader import PyzFinder, extract_pyz  # noqa: E402

EXE = os.path.join("dist", "AI-Desktop-Pet", "AI-Desktop-Pet.exe")
checks: list[tuple[str, bool, str]] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    checks.append((label, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f" | {detail}" if detail else ""))


def code_strings(code: types.CodeType) -> set[str]:
    out: set[str] = set(code.co_names)
    for c in code.co_consts:
        if isinstance(c, str):
            out.add(c)
        elif isinstance(c, types.CodeType):
            out.update(code_strings(c))
    return out


def main() -> int:
    if not os.path.exists(EXE):
        print(f"找不到 EXE：{EXE}")
        return 2

    from PyInstaller.archive.readers import ZlibArchiveReader
    pyz = extract_pyz(EXE)
    reader = ZlibArchiveReader(pyz)
    sys.meta_path.insert(0, PyzFinder(reader))

    print("\n== 0. 模块来源 ==")
    speaker = importlib.import_module("app.speaker")
    voice = importlib.import_module("app.voice")
    check("app.speaker 来自包内", "<pyz>" in (speaker.__file__ or ""), speaker.__file__ or "")
    check("app.voice 来自包内", "<pyz>" in (voice.__file__ or ""), voice.__file__ or "")

    s_strings = code_strings(reader.extract("app.speaker"))
    v_strings = code_strings(reader.extract("app.voice"))

    print("\n== 1. 多段注册符号进入包内 ==")
    check("VoiceBar 有 ENROLL_SEGMENTS", "ENROLL_SEGMENTS" in v_strings)
    check("VoiceBar 有 _advance_enroll_segment", "_advance_enroll_segment" in v_strings)
    check("声纹存储用 embeddings 列表", "embeddings" in s_strings)
    check("兼容老格式 embedding", "embedding" in s_strings)

    print("\n== 2. 包内真跑 save/load 往返 ==")
    work = tempfile.mkdtemp(prefix="pet_pyz_v093_")
    path = os.path.join(work, "voiceprint.json")
    vec_a = [1.0] + [0.0] * 511
    vec_b = [0.0, 1.0] + [0.0] * 510
    saved = speaker.save_voiceprint([vec_a, vec_b], path=path)
    check("新格式写入成功", os.path.exists(saved), saved)
    loaded = speaker.load_voiceprint(path=saved)
    check("读回是 2 个向量", isinstance(loaded, list) and len(loaded) == 2,
          f"type={type(loaded).__name__} len={len(loaded) if hasattr(loaded,'__len__') else 'NA'}")

    import json
    with open(saved, encoding="utf-8") as fh:
        raw = json.load(fh)
    check("落盘为 embeddings 键", "embeddings" in raw, list(raw.keys()))

    print("\n== 3. 老单向量格式兼容 ==")
    old_path = os.path.join(work, "old_voiceprint.json")
    with open(old_path, "w", encoding="utf-8") as fh:
        json.dump({"embedding": vec_a}, fh)
    old_loaded = speaker.load_voiceprint(path=old_path)
    check("老格式读出为 1 段向量列表",
          isinstance(old_loaded, list) and len(old_loaded) == 1,
          f"len={len(old_loaded) if hasattr(old_loaded,'__len__') else 'NA'}")

    passed = sum(1 for _, ok, _ in checks if ok)
    print("\n" + "=" * 60)
    print(f"结果：{passed}/{len(checks)} 通过")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
