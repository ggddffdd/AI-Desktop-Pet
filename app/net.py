"""Network access policy for model and voice requests.

Python's urllib reads the Windows Internet Settings proxy automatically. A
stale proxy (for example a closed 127.0.0.1:7890) then makes every request fail
with WinError 10061 before it reaches the service.  This module makes the
policy explicit:

- empty / "direct" / "none" / "off": bypass system and environment proxies
- "system" / "env" / "auto": follow the operating-system proxy settings
- an http(s) URL (or host:port): use that proxy
"""
import urllib.request
from urllib.parse import urlsplit


def normalize_proxy(value):
    """Return '', 'system', or a validated http(s) proxy URL."""
    text = str(value or "").strip()
    if not text:
        return ""
    lowered = text.lower()
    if lowered in ("direct", "none", "off"):
        return ""
    if lowered in ("system", "env", "auto"):
        return "system"
    if "://" not in text:
        text = "http://" + text
    parsed = urlsplit(text)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("代理地址必须是 http(s) URL 或 system")
    try:
        parsed.port
    except ValueError as exc:
        raise ValueError("代理地址的端口无效") from exc
    return text


def configured_proxy(config):
    ai = config.get("ai", {}) if isinstance(config, dict) else {}
    return normalize_proxy(ai.get("proxy", "") if isinstance(ai, dict) else "")


def build_opener(config):
    proxy = configured_proxy(config)
    if proxy == "system":
        # No explicit ProxyHandler: urllib follows environment/registry settings.
        return urllib.request.build_opener()
    if not proxy:
        # An empty mapping disables the default system proxy handlers.
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy})
    )


def urlopen(request, config=None, timeout=60):
    return build_opener(config).open(request, timeout=timeout)


def describe(config):
    proxy = configured_proxy(config)
    if proxy == "system":
        return "跟随系统代理"
    if not proxy:
        return "直连"
    return "自定义代理"
