"""本地离线语音识别（v0.78.0）：sherpa-onnx SenseVoice，零 API 费用、断网可用。

设计对齐 speaker.py 的声纹服务：纯 Python + numpy + sherpa-onnx，无 Qt 依赖，
便于单元测试。sherpa-onnx 的契约是「模型/流对象在调用线程内创建使用，不跨线程
共享」，因此用一个常驻 daemon 线程持有唯一 OfflineRecognizer，任务进队列串行
执行，调用方拿 Future 等待结果。

模型：sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17（int8 239MB，
Apache-2.0），只识别 16k 单声道 float32；录音端 int16 WAV 由 wav_to_float16k
解码并按需重采样。
"""
import concurrent.futures
import io
import os
import queue
import re
import threading
import wave
from pathlib import Path

SAMPLE_RATE = 16000
MODEL_DIR_NAME = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
DEFAULT_TIMEOUT = 60.0
# SenseVoice 会在文本里夹带 <|ZH|>/<|NEUTRAL|> 之类的标记，识别结果交给
# 聊天层前统一剥掉，避免把它们当成指令内容。
_TAG_RE = re.compile(r"<\|[^|]*\|>")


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


def wav_to_float16k(wav_bytes):
    """int16 WAV bytes -> 单声道 float32 samples @16k（纯逻辑，可单测）。"""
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
        count = max(1, round(len(samples) * SAMPLE_RATE / rate))
        src = np.arange(len(samples), dtype=np.float32)
        dst = np.arange(count, dtype=np.float32) * rate / SAMPLE_RATE
        samples = np.interp(dst, src, samples).astype(np.float32)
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
            task = self._tasks.get()
            if task is None:
                return
            future, wav_bytes = task
            try:
                if self._asr is None:
                    self._asr = SenseVoiceAsr()
                future.set_result(self._asr.recognize_wav(wav_bytes))
            except Exception as exc:  # noqa: BLE001 — 如实回传，不吞异常
                future.set_exception(exc)
            finally:
                self._tasks.task_done()

    def submit(self, wav_bytes, timeout=DEFAULT_TIMEOUT):
        """提交一次识别，返回转写文本。异常原样抛给调用方。"""
        self._ensure_started()
        future = concurrent.futures.Future()
        self._tasks.put((future, bytes(wav_bytes)))
        return future.result(timeout=float(timeout or DEFAULT_TIMEOUT))

    def asr_loaded(self):
        """诊断/测试用：模型是否已加载（不触发加载）。"""
        return self._asr is not None
