"""v1.0.22 包内验证：通用 ASR 同音纠错真从包内字节码加载并真调用。

- app.text_utils._char_reading_sets：从包内 PYZ 导入，真调「质朴青言」，
  确认「朴」的读音集合含 pu（pypinyin 依赖必须真打进包）
- app.voice._reading_sets_match：包内真调逐字读音判定
- 真调 correct_asr_app_names 端到端：质朴青言→智谱清言，误伤样本不纠
- main 是入口脚本在 CArchive 不在 PYZ，本次不改 main，跳过
"""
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
    tmp = tempfile.mkdtemp(prefix="verify_asr_v122_")
    os.environ["PET_JOURNAL_DIR"] = tmp

    from PyInstaller.archive.readers import ZlibArchiveReader
    pyz_path = _pyz_loader.extract_pyz(str(EXE))
    sys.meta_path.insert(0, _pyz_loader.PyzFinder(ZlibArchiveReader(pyz_path)))

    import importlib

    print("=== 一、text_utils._char_reading_sets（包内真调用 + pypinyin 依赖）===")
    tu = importlib.import_module("app.text_utils")
    check("包内路径来自 PYZ", "pyz" in str(tu.__file__).lower(), str(tu.__file__))
    sets = tu._char_reading_sets("质朴青言")
    check("逐字读音集非 None", sets is not None, "pypinyin 是否打进包？")
    if sets:
        check("「朴」含 pu", "pu" in sets[1], str(sets[1]))
        check("「朴」含 piao", "piao" in sets[1], str(sets[1]))

    print("=== 二、voice 逐字判定 + 端到端纠错（包内真调用）===")
    voice = importlib.import_module("app.voice")
    check("voice 来自 PYZ", "pyz" in str(voice.__file__).lower(), str(voice.__file__))
    check("_reading_sets_match 命中质朴青言",
          voice._reading_sets_match(tu._char_reading_sets("质朴青言"),
                                    tu._char_reading_sets("智谱清言"), limit=0))
    got = voice.correct_asr_app_names("帮我打开质朴青言", ["智谱清言"])
    check("端到端 质朴青言→智谱清言", got == "帮我打开智谱清言", repr(got))
    got2 = voice.correct_asr_app_names("帮我打开质朴轻盈", ["智谱清言"])
    check("误伤防护 质朴轻盈不纠", got2 == "帮我打开质朴轻盈", repr(got2))

    print("=" * 60)
    if failures:
        print("FAIL (%d): %s" % (len(failures), ", ".join(failures)))
        return 1
    print("ALL OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
