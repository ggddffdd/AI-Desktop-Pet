"""本地离线语音识别（v0.78.0）：sherpa-onnx SenseVoice，零 API 费用、断网可用。

设计对齐 speaker.py 的声纹服务：纯 Python + numpy + sherpa-onnx，无 Qt 依赖，
便于单元测试。sherpa-onnx 的契约是「模型/流对象在调用线程内创建使用，不跨线程
共享」，因此用一个常驻 daemon 线程持有唯一 OfflineRecognizer，任务进队列串行
执行，调用方拿 Future 等待结果。

模型：sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17（int8 239MB，
Apache-2.0），只识别 16k 单声道 float32；录音端 int16 WAV 由 wav_to_float16k
解码并按需重采样（v1.0.26 起带抗混叠低通，见 resample 模块）。
"""
import concurrent.futures
import io
import os
import queue
import re
import threading
import time
import wave
from pathlib import Path

from . import resample

SAMPLE_RATE = 16000
MODEL_DIR_NAME = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
DEFAULT_TIMEOUT = 60.0
# SenseVoice 会在文本里夹带 <|ZH|>/<|NEUTRAL|> 之类的标记，识别结果交给
# 聊天层前统一剥掉，避免把它们当成指令内容。
_TAG_RE = re.compile(r"<\|[^|]*\|>")
# v1.0.26：转写模型的推理线程数默认 4。实测（i5-13420H，合成语音每句约 3.3 秒，
# 去掉预热后的中位耗时）：1 线程 284 ms、2 线程 194 ms、4 线程 82 ms，
# 6 线程 75 ms、8 线程 83 ms——4 线程之后不再变快。可在 config.system.asr_threads 改。
DEFAULT_THREADS = 4
MAX_THREADS = 16
# v1.0.29：闲置多久释放转写模型（默认 10 分钟，0 = 不释放）。239MB 的模型常驻
# 只在语音频繁时划算；一直开着白白占内存，下次用时重新加载即可。
DEFAULT_IDLE_UNLOAD_SECONDS = 600
IDLE_CHECK_SECONDS = 5.0


def model_dir():
    """解析 SenseVoice 模型目录（源码树或打包解压目录）。"""
    from . import config as cfg
    return Path(cfg.resource(os.path.join("models", MODEL_DIR_NAME)))


def model_ready():
    """模型文件是否齐全（不加载，供界面提示/降级判断）。"""
    d = model_dir()
    return (d / "model.int8.onnx").is_file() and (d / "tokens.txt").is_file()


def clean_text(text):
    """剥掉 SenseVoice 内嵌标记，返回干净文本。"""
    return _TAG_RE.sub("", str(text or "")).strip()


def asr_threads():
    """转写模型的推理线程数：config.system.asr_threads，缺省或读不到配置时用默认值。

    在模型加载时读一次，所以改了配置要重启（或等模型闲置卸载后重新加载）才生效。
    """
    try:
        from . import config as cfg

        value = int((cfg.load().get("system") or {}).get("asr_threads", DEFAULT_THREADS))
    except Exception:
        return DEFAULT_THREADS
    return max(1, min(MAX_THREADS, value))


def idle_unload_seconds():
    """闲置多少秒释放转写模型；0 表示一直留着。读不到配置用默认 10 分钟。"""
    try:
        from . import config as cfg

        value = int((cfg.load().get("system") or {}).get(
            "asr_idle_unload_seconds", DEFAULT_IDLE_UNLOAD_SECONDS))
    except Exception:
        return DEFAULT_IDLE_UNLOAD_SECONDS
    return max(0, value)


def wav_to_float16k(wav_bytes):
    """int16 WAV bytes -> 单声道 float32 samples @16k（纯逻辑，可单测）。

    输入不是 16k 时用带抗混叠低通的重采样（v1.0.26）：此前是线性插值，没有低通，
    48k/44.1k 降到 16k 时 8 kHz 以上的成分会折叠进语音频带。
    """
    import numpy as np
    with wave.open(io.BytesIO(wav_bytes), "rb") as w:
        channels = int(w.getnchannels())
        width = int(w.getsampwidth())
        rate = int(w.getframerate())
        frames = w.readframes(w.getnframes())
    if width != 2:
        raise ValueError("本地识别只支持 16-bit PCM 录音")
    if channels < 1 or rate < 1:
        raise ValueError("录音格式无效")
    samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1, dtype=np.float32)
    if rate != SAMPLE_RATE:
        samples = resample.resample(samples, rate, SAMPLE_RATE)
    return samples


class SenseVoiceAsr:
    """懒加载 OfflineRecognizer；所有模型/流对象只在调用线程内创建使用。"""

    def __init__(self, language="zh", use_itn=True, num_threads=1):
        self.language = str(language or "zh")
        self.use_itn = bool(use_itn)
        self.num_threads = max(1, int(num_threads))
        self._recognizer = None

    def load(self):
        """加载模型，失败抛 RuntimeError 并给出可操作原因。"""
        if self._recognizer is not None:
            return
        d = model_dir()
        model = d / "model.int8.onnx"
        tokens = d / "tokens.txt"
        if not model.is_file() or not tokens.is_file():
            raise RuntimeError("本地语音识别模型缺失，无法离线转写。")
        try:
            import sherpa_onnx
        except ImportError as exc:
            raise RuntimeError("缺少本地语音识别运行库（sherpa-onnx/numpy）。") from exc
        self._recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(model),
            tokens=str(tokens),
            num_threads=self.num_threads,
            sample_rate=SAMPLE_RATE,
            language=self.language,
            use_itn=self.use_itn,
            provider="cpu",
        )

    def recognize_samples(self, samples):
        self.load()
        if not len(samples):
            return ""
        stream = self._recognizer.create_stream()
        stream.accept_waveform(SAMPLE_RATE, list(samples))
        self._recognizer.decode_stream(stream)
        return clean_text(stream.result.text)

    def recognize_wav(self, wav_bytes):
        return self.recognize_samples(wav_to_float16k(wav_bytes))


class LocalAsrService:
    """常驻单线程复用一个 SenseVoiceAsr，避免每句话重新加载 239MB 模型。

    契约与 SpeakerVerifierService 一致：唯一实例在专用 daemon 线程内持有，
    所有识别任务进队列串行执行，Future 回传文本；异常原样抛给调用方，不吞。
    """

    _instance = None
    _instance_lock = threading.Lock()

    def __init__(self):
        self._tasks = queue.Queue()
        self._asr = None        # 只在 _worker 线程内创建/使用
        self._thread = None
        self._start_lock = threading.Lock()
        self._last_used = 0.0   # v1.0.29：最后一次识别结束的时间（monotonic）
        self._clock = time.monotonic

    @classmethod
    def get_instance(cls):
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def _ensure_started(self):
        with self._start_lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._worker, name="local-asr", daemon=True
                )
                self._thread.start()

    def _worker(self):
        while True:
            try:
                # 带超时取任务：没有新语音时也能定期检查闲置、把 239MB 模型放掉。
                task = self._tasks.get(timeout=IDLE_CHECK_SECONDS)
            except queue.Empty:
                self.release_if_idle()
                continue
            if task is None:
                return
            future, wav_bytes = task
            try:
                future.set_result(self._recognize(wav_bytes))
            except Exception as exc:  # noqa: BLE001 — 如实回传，不吞异常
                future.set_exception(exc)
            finally:
                self._tasks.task_done()

    def _recognize(self, wav_bytes):
        """执行一次识别；每次结束都记下时间，供闲置卸载判断。"""
        if self._asr is None:
            self._asr = SenseVoiceAsr(num_threads=asr_threads())
        try:
            return self._asr.recognize_wav(wav_bytes)
        finally:
            self._last_used = self._clock()

    def release_if_idle(self, now=None):
        """闲置超过配置秒数就释放模型；返回是否真的释放了。0 = 永不释放。"""
        if self._asr is None:
            return False
        limit = idle_unload_seconds()
        if limit <= 0:
            return False
        current = self._clock() if now is None else float(now)
        if current - self._last_used < limit:
            return False
        self._asr = None
        return True

    def submit(self, wav_bytes, timeout=DEFAULT_TIMEOUT):
        """提交一次识别，返回转写文本。异常原样抛给调用方。"""
        self._ensure_started()
        future = concurrent.futures.Future()
        self._tasks.put((future, bytes(wav_bytes)))
        return future.result(timeout=float(timeout or DEFAULT_TIMEOUT))

    def asr_loaded(self):
        """诊断/测试用：模型是否已加载（不触发加载）。"""
        return self._asr is not None
