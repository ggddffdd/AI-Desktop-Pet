"""v0.78.0 变异必红检查（本地离线 ASR：分流 / 标记清洗 / 重采样 / 缺 Key 拦截）。

每个变异点：备份 → 改坏源码 → 跑对应判据测试必须返回非 0 → 还原 → 跑测试必须绿。
脚本自行还原，绝不用 git restore（避免误伤其它改动）。
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

# (文件, 备份后缀, 原串, 改坏串, 判据测试模块, 说明)
MUTATIONS = [
    # ---- 引擎分流 ----
    ("app/voice.py", ".bak-v078a1",
     '        engine = str(system.get("asr_engine", "local") or "local").strip().lower()\n',
     '        engine = "cloud"\n',
     "tests.test_voice_provider",
     "A1 asr_engine 默认 local 被写死 cloud（本地档失效）"),
    ("app/voice.py", ".bak-v078a2",
     '            if not self.api_key:\n'
     '                msg = (\n'
     '                    "云端语音转写需要一把 DeepSeek Key；朗读走免费通道不受影响。"',
     '            if False:\n'
     '                msg = (\n'
     '                    "云端语音转写需要一把 DeepSeek Key；朗读走免费通道不受影响。"',
     "tests.test_voice_provider",
     "A2 云端缺 Key 拦截失效（会发 401 请求）"),
    # ---- 标记清洗 ----
    ("app/local_asr.py", ".bak-v078b1",
     '    return _TAG_RE.sub("", str(text or "")).strip()\n',
     '    return str(text or "").strip()\n',
     "tests.test_local_asr",
     "B1 SenseVoice 标记清洗失效（<|ZH|>漏进指令）"),
    # ---- 重采样 ----
    # v1.0.26：线性插值换成带抗混叠的 resample.resample，锚点跟着挪到新调用上；
    # 判据不变——重采样被关掉时 tests.test_local_asr 必须变红。
    ("app/local_asr.py", ".bak-v078b2",
     '    if rate != SAMPLE_RATE:\n'
     '        samples = resample.resample(samples, rate, SAMPLE_RATE)\n',
     '    if False:\n'
     '        samples = resample.resample(samples, rate, SAMPLE_RATE)\n',
     "tests.test_local_asr",
     "B2 8k 录音不重采样到 16k（模型输入错采样率）"),
    # ---- 本地模型缺失拦截 ----
    ("app/voice.py", ".bak-v078a3",
     '            if not local_asr.model_ready():\n'
     '                msg = (\n'
     '                    "本地语音识别模型缺失，无法转写。请确认安装包完整；"',
     '            if False:\n'
     '                msg = (\n'
     '                    "本地语音识别模型缺失，无法转写。请确认安装包完整；"',
     "tests.test_voice_provider",
     "C1 本地模型缺失拦截失效（模型丢了还硬送识别）"),
]


def run_test(module):
    return subprocess.run(
        [PY, "-m", "unittest", module], cwd=ROOT,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode


def main():
    results = []
    for rel, bak, old, new, test_module, desc in MUTATIONS:
        path = os.path.join(ROOT, rel)
        backup = path + bak
        if os.path.exists(backup):
            print(f"FAIL {desc}: 备份已存在 {backup}")
            return 1
        with open(path, "r", encoding="utf-8") as f:
            original = f.read()
        if old not in original:
            print(f"FAIL {desc}: 注入点未找到")
            return 1
        shutil.copy2(path, backup)
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(original.replace(old, new, 1))
            red = run_test(test_module)
            with open(path, "w", encoding="utf-8") as f:
                f.write(original)
            green = run_test(test_module)
            ok = red != 0 and green == 0
            results.append(ok)
            print(f"{'OK  ' if ok else 'FAIL'} {desc}: red={red} green={green}")
        finally:
            if os.path.exists(backup):
                if not os.path.exists(path):
                    shutil.copy2(backup, path)
                os.remove(backup)
    passed = sum(results)
    print(f"\n{passed}/{len(results)} mutations detected")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
