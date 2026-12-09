"""v1.0.23 包内验证：英文动作词判据真从包内字节码加载并真调用。

照抄 v1.0.22 的 PYZ 方式：不能靠 sys.path（本机其他 app 包会抢先），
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
    tmp = tempfile.mkdtemp(prefix="verify_asr_english_v123_")
    os.environ["PET_JOURNAL_DIR"] = tmp

    from PyInstaller.archive.readers import ZlibArchiveReader
    pyz_path = _pyz_loader.extract_pyz(str(EXE))
    sys.meta_path.insert(0, _pyz_loader.PyzFinder(ZlibArchiveReader(pyz_path)))

    print("=== 包内 voice 英文打开意图判据 ===")
    voice = importlib.import_module("app.voice")
    check("voice 来自 PYZ", "pyz" in str(voice.__file__).lower(), str(voice.__file__))

    for word in ("open", "launch", "start", "run"):
        check(f"英文动词放行 {word}",
              voice._ASR_ACTION_INTENT.search(f"{word} app") is not None)

    for word in ("opened", "reopen", "runner", "under", "starting"):
        check(f"词边界拒绝 {word}", voice._ASR_ACTION_INTENT.search(word) is None)

    check("大小写不敏感", voice._ASR_ACTION_INTENT.search("OPEN app") is not None)

    print("=== 端到端纠错（包内真调用）===")
    got = voice.correct_asr_app_names("launch 小臭文AI", ["小臭玩AI"])
    check("英文意图触发 L1 纠错", got == "launch 小臭玩AI", repr(got))
    got2 = voice.correct_asr_app_names("帮我打开小臭文AI", ["小臭玩AI"])
    check("中文意图不回退", got2 == "帮我打开小臭玩AI", repr(got2))
    got3 = voice.correct_asr_app_names("what is 小臭文AI", ["小臭玩AI"])
    check("无意图英文提问不误改", got3 == "what is 小臭文AI", repr(got3))

    print("=" * 60)
    if failures:
        print("FAIL (%d): %s" % (len(failures), ", ".join(failures)))
        return 1
    print("ALL OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
