"""主动提示：只在“你正在做事的那一刻”开口，不设定时器、不后台轮询。

两条触发来源：
- 你复制了一段文字（剪贴板事件）
- 你把文件拖到了桌宠身上（拖放事件）

判定全在这里，UI 只负责把返回的提示语显示成浮条。
默认关闭（`proactive.enabled = false`），在设置里打开后才生效。
"""
import hashlib
import time

DEFAULTS = {
    "enabled": False,
    "clipboard": True,
    "file_drop": True,
    "cooldown_seconds": 90,
    "min_chars": 40,
    "max_chars": 3000,
    "max_per_hour": 20,
}

CLIPBOARD_CAPTION = "刚复制了 {chars} 字"
FILE_CAPTION = "收到文件：{name}"

# 拖进来时不值得打扰的扩展名
IGNORED_SUFFIXES = (
    ".exe", ".dll", ".msi", ".zip", ".7z", ".rar", ".iso", ".bin", ".dat",
)


def _digest(text):
    return hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest()


class ProactiveAssistant:
    """决定“现在要不要开口”。纯逻辑，方便单测。"""

    def __init__(self, config=None, clock=None):
        self._config = dict(DEFAULTS)
        self.update_config(config)
        self._clock = clock or time.monotonic
        self._last_shown = {}
        self._last_digest = {}
        self._suppress_until = 0.0
        self._shown_in_window = []
        self.shown_total = 0

    # ---------- 配置 ----------
    def update_config(self, config):
        raw = {}
        if isinstance(config, dict):
            raw = config.get("proactive") or {}
        if not isinstance(raw, dict):
            raw = {}
        merged = dict(DEFAULTS)
        for key, default in DEFAULTS.items():
            if key not in raw:
                continue
            value = raw[key]
            if isinstance(default, bool):
                merged[key] = bool(value)
            elif isinstance(default, int):
                try:
                    merged[key] = int(value)
                except (TypeError, ValueError):
                    merged[key] = default
        merged["cooldown_seconds"] = max(10, min(int(merged["cooldown_seconds"]), 3600))
        merged["min_chars"] = max(1, min(int(merged["min_chars"]), 1000))
        merged["max_chars"] = max(merged["min_chars"], min(int(merged["max_chars"]), 20000))
        merged["max_per_hour"] = max(1, min(int(merged["max_per_hour"]), 200))
        self._config = merged
        return merged

    def config(self):
        return dict(self._config)

    def enabled(self, kind=None):
        if not self._config.get("enabled"):
            return False
        if kind is None:
            return True
        return bool(self._config.get(kind, False))

    # ---------- 冷却 ----------
    def suppress(self, seconds=2.0):
        """临时闭嘴（例如划词功能自己动了剪贴板）。"""
        self._suppress_until = self._clock() + max(0.0, float(seconds))

    def _gate(self, kind):
        now = self._clock()
        if now < self._suppress_until:
            return False
        last = self._last_shown.get(kind, 0.0)
        if last and now - last < self._config["cooldown_seconds"]:
            return False
        window = [stamp for stamp in self._shown_in_window if now - stamp < 3600]
        self._shown_in_window = window
        if len(window) >= self._config["max_per_hour"]:
            return False
        return True

    def _mark(self, kind, digest=""):
        now = self._clock()
        self._last_shown[kind] = now
        self._shown_in_window.append(now)
        if digest:
            self._last_digest[kind] = digest
        self.shown_total += 1

    # ---------- 触发 ----------
    def maybe_clipboard(self, text):
        """复制了文本 → 返回提示语；不该开口时返回 None。"""
        if not self.enabled("clipboard"):
            return None
        text = (text or "").strip()
        if not text:
            return None
        chars = len(text)
        if chars < self._config["min_chars"] or chars > self._config["max_chars"]:
            return None
        fingerprint = _digest(text)
        if self._last_digest.get("clipboard") == fingerprint:
            return None
        if not self._gate("clipboard"):
            return None
        self._mark("clipboard", fingerprint)
        return CLIPBOARD_CAPTION.format(chars=chars)

    def maybe_file_drop(self, paths):
        """拖入文件 → 返回提示语；不该开口时返回 None。"""
        if not self.enabled("file_drop"):
            return None
        if not paths:
            return None
        interesting = []
        for path in paths:
            name = str(path or "").strip()
            if not name:
                continue
            if name.lower().endswith(IGNORED_SUFFIXES):
                continue
            interesting.append(name)
        if not interesting:
            return None
        if not self._gate("file_drop"):
            return None
        self._mark("file_drop")
        first = interesting[0].replace("\\", "/").rstrip("/").split("/")[-1]
        if len(interesting) > 1:
            return f"收到 {len(interesting)} 个文件：{first} 等"
        return FILE_CAPTION.format(name=first)
