"""Local speaker verification (声纹确认) for the desktop pet.

用来解决"唤醒后旁人说话/电视声被当成指令"的问题：唤醒词只证明有人喊了
"小伴小伴"，不证明说话的是主人。这里在需求语音送 ASR 之前，先用本地
3D-Speaker 模型提取声纹，与主人注册的声纹比对，非主人直接拦下。

纯 Python + numpy + sherpa-onnx，无 Qt 依赖，便于单元测试。
模型：3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx（Apache-2.0，38MB）。
"""
import concurrent.futures
import json
import math
import os
from pathlib import Path
import queue
import threading

# 声纹文件存用户数据目录（不进项目目录，不随仓库/打包分发）。
VOICEPRINT_FILE = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "AI-Desktop-Pet", "voiceprint.json",
)
SAMPLE_RATE = 16000
# cosine 相似度阈值：3D-Speaker 同一人通常 >0.7，不同人 <0.3。
# 取 0.5 兼顾鲁棒性；可在 config 里覆盖。
DEFAULT_THRESHOLD = 0.5


def model_path():
    """Resolve the speaker model from the app's resource tree."""
    from . import config as cfg
    return Path(cfg.resource(os.path.join(
        "models", "3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k", "model.onnx"
    )))


def cosine(a, b):
    """Cosine similarity of two embedding vectors; 0 if either is degenerate."""
    if not a or not b:
        return 0.0
    dot = sum(float(x) * float(y) for x, y in zip(a, b))
    na = math.sqrt(sum(float(x) * float(x) for x in a))
    nb = math.sqrt(sum(float(y) * float(y) for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


class SpeakerVerifier:
    """Wrap sherpa-onnx speaker embedding; lazy-loads the ONNX model.

    All model/stream objects are created and used inside the calling worker
    thread; do not share one instance across threads.
    """

    def __init__(self, threshold=DEFAULT_THRESHOLD):
        self.threshold = float(threshold or DEFAULT_THRESHOLD)
        self._extractor = None
        self._dim = 0

    def load(self):
        """Load the ONNX model. Raises RuntimeError with an actionable message."""
        if self._extractor is not None:
            return
        path = model_path()
        if not path.is_file():
            raise RuntimeError("声纹模型文件缺失，无法启用声纹确认。")
        try:
            import numpy as np
            import sherpa_onnx
        except ImportError as exc:
            raise RuntimeError("缺少声纹运行库（sherpa-onnx/numpy）。") from exc
        self._np = np
        config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(path), num_threads=1, provider="cpu"
        )
        self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
        self._dim = int(self._extractor.dim)

    def embedding(self, samples):
        """Extract a normalized embedding from a flat float32 PCM sequence (16k)."""
        self.load()
        stream = self._extractor.create_stream()
        data = list(samples) if hasattr(samples, "__len__") else list(float(x) for x in samples)
        stream.accept_waveform(SAMPLE_RATE, data)
        stream.input_finished()
        if not self._extractor.is_ready(stream):
            raise RuntimeError("音频太短，无法提取声纹。")
        vec = list(self._extractor.compute(stream))
        # L2 normalize so cosine is just a dot product later; store as plain list.
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def verify(self, samples, enrolled):
        """Return (passed: bool, score: float) against enrolled embedding(s).

        v0.93.0：enrolled 现在是「向量的列表」（load_voiceprint 的返回值，
        一段录音对应一个向量，至少一个）——与每个向量分别算 cosine 相似度，
        取其中最高分作为判定依据，只要像其中任意一段就算通过。不对多个分数
        取平均：平均会被「某一段录得比较差」拖累整体分数，而「像任意一段」
        正是多段录音想要的泛化效果——各段录音覆盖的音量/语速/情绪差异，
        只要新的一句话落在任意一段的「相似范围」内就应该通过。

        兼容调用方可能仍传入单个向量（扁平数字列表）的情况，自动识别。
        """
        vectors = _normalize_embeddings_input(enrolled)
        if not vectors:
            return False, 0.0
        emb = self.embedding(samples)
        best_score = max(cosine(emb, vec) for vec in vectors)
        return best_score >= self.threshold, best_score


class SpeakerVerifierService:
    """v0.77.0：常驻单线程复用一个 SpeakerVerifier，避免每句话重新加载 38MB ONNX。

    SpeakerVerifier 的契约是「模型/流对象在调用线程内创建使用，不跨线程共享」。
    这里用一个专用 daemon 线程持有唯一实例：所有验证任务进队列、在该线程内串行
    执行，首次任务时懒加载模型一次，后续复用。调用方拿 concurrent.futures.Future
    等待结果（线程安全）。服务进程级单例，可重复 start 而不重复加载。
    """

    _instance = None
    _instance_lock = threading.Lock()

    def __init__(self):
        self._tasks = queue.Queue()
        self._verifier = None       # 只在 _worker 线程内创建/使用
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
                    target=self._worker, name="speaker-verifier", daemon=True
                )
                self._thread.start()

    def _worker(self):
        while True:
            task = self._tasks.get()
            if task is None:
                return
            future, samples, enrolled, threshold = task
            try:
                if self._verifier is None:
                    self._verifier = SpeakerVerifier(threshold=threshold)
                else:
                    self._verifier.threshold = threshold
                future.set_result(self._verifier.verify(samples, enrolled))
            except Exception as exc:  # noqa: BLE001 — 如实回传，不吞异常
                future.set_exception(exc)
            finally:
                self._tasks.task_done()

    def submit(self, samples, enrolled, threshold=DEFAULT_THRESHOLD, timeout=30.0):
        """提交一次验证，返回 (passed, score)。异常原样抛给调用方。"""
        self._ensure_started()
        future = concurrent.futures.Future()
        self._tasks.put((future, samples, enrolled, float(threshold or DEFAULT_THRESHOLD)))
        return future.result(timeout=timeout)

    def verifier_loaded(self):
        """诊断/测试用：模型是否已加载（不触发加载）。"""
        return self._verifier is not None


def load_voiceprint(path=None):
    """Return the enrolled embeddings as a list of vectors, or None if absent.

    v0.93.0：注册从「录一次存一个向量」改成「录多段存多个向量」（根因：
    单次约 3 秒生成的单一声纹向量样本量小、泛化差，v0.68.0 记为待排期的
    根本修复，这里补上）。磁盘格式同时兼容两种历史写法：
      旧格式（v0.93.0 之前）：{"embedding": [float, ...]}      —— 单向量
      新格式（v0.93.0 起）：  {"embeddings": [[float, ...], ...]} —— 多向量
    旧文件不强制用户重新录入——按「只有一段」的多向量声纹对待，自动兼容；
    下次重新录入时会按新格式覆盖保存。返回值统一是「向量列表」（至少一个
    向量），调用方（verify）不需要关心磁盘上到底是哪种历史格式。
    """
    target = path or VOICEPRINT_FILE
    try:
        with open(target, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    multi = data.get("embeddings")
    if isinstance(multi, list) and multi:
        vectors = []
        for vec in multi:
            if isinstance(vec, list) and vec:
                try:
                    vectors.append([float(x) for x in vec])
                except (TypeError, ValueError):
                    continue
        if vectors:
            return vectors
    single = data.get("embedding")
    if isinstance(single, list) and single:
        try:
            return [[float(x) for x in single]]
        except (TypeError, ValueError):
            return None
    return None


def save_voiceprint(embeddings, path=None):
    """Persist one or more enrolled embeddings. Returns the file path.

    v0.93.0：接受一个向量的列表（多段录音分别提取的结果），不取平均存
    单个向量——平均会抹平各段录音之间本来就有价值的声学差异，削弱而不是
    提升泛化能力。为了兼容调用方历史上可能传入「单个向量」（而不是
    「向量的列表」）的写法，这里按元素类型自动识别：传入的是扁平的数字
    列表就当成单向量包一层；传入的是「列表的列表」就按多向量原样存。
    """
    target = path or VOICEPRINT_FILE
    vectors = _normalize_embeddings_input(embeddings)
    if not vectors:
        raise ValueError("没有可保存的声纹向量。")
    os.makedirs(os.path.dirname(target), exist_ok=True)
    payload = {
        "sample_rate": SAMPLE_RATE,
        "dim": len(vectors[0]),
        "embeddings": [list(vec) for vec in vectors],
    }
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f)
    os.replace(tmp, target)
    return target


def _normalize_embeddings_input(embeddings):
    """把 save_voiceprint 的输入统一成「向量的列表」。

    单向量输入（扁平数字列表，如 [0.1, 0.2, ...]）识别依据：第一个元素是
    数字而不是列表。多向量输入（[[...], [...], ...]）原样接受。
    """
    items = list(embeddings or [])
    if not items:
        return []
    if isinstance(items[0], (list, tuple)):
        return [list(vec) for vec in items if vec]
    return [list(items)]


def voiceprint_exists(path=None):
    return load_voiceprint(path or VOICEPRINT_FILE) is not None
