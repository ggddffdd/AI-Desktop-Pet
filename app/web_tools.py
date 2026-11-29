"""联网检索与网页正文提取（v0.80.0）：只读、免 Key、纯 HTTP。

背景：此前查资料要么靠模型猜，要么得拉起整个 Edge CDP / BrowserSkill。
本模块提供两个低开销只读工具：
- ``search(query)``：Bing 网页版检索，返回结构化标题/URL/摘要（免 Key）。
- ``fetch(url, max_chars)``：抓网页正文，bs4 去脚本/样式/导航后取纯文本。

安全边界（重要）：
- **SSRF 拦截**：拒绝内网/回环/链路本地/云元数据/CGNAT 地址；域名解析出的
  每个 IP 都必须是公网；重定向链每一跳都重新校验（防绕过）。
- 只做只读 GET，绝不 POST、绝不跟随非 http(s) 协议。
- 不加 web_domains 白名单（大哥 2026-11-29 拍板"两者都不受白名单"），
  但 SSRF 拦截是底线，不受该决定影响。
- 依赖：requests + bs4 + lxml（三者均已在包内，无新依赖）。

所有网络失败降级为 structured ``{"ok": False, "error": ...}``，绝不谎报正常；
参数非法抛 ValueError（由 run_readonly_tool 统一转成可读提示）。
"""
from __future__ import annotations

import ipaddress
import re
import socket
import time
from urllib.parse import urlencode, urljoin, urlsplit

BING_ENDPOINT = "https://www.bing.com/search"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
DEFAULT_TIMEOUT = 15
MAX_RETRIES = 2           # Bing 偶发 0 字节，最多重试 2 次
MAX_QUERY_CHARS = 120
MAX_RESULTS = 10
DEFAULT_MAX_CHARS = 12000
MIN_MAX_CHARS = 1000
MAX_MAX_CHARS = 30000

# is_global() 已挡住绝大多数私有/保留地址；这里补 CGNAT 与文档/基准网段。
_BLOCKED_NETWORKS = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "100.64.0.0/10",     # CGNAT / 部分云元数据
        "192.0.0.0/24",      # IETF 协议分配
        "198.18.0.0/15",     # 基准测试专用
    )
)

_DROP_TAGS = (
    "script", "style", "noscript", "nav", "header", "footer", "aside",
    "form", "iframe", "svg", "template", "select", "button",
)


def clamp_query(query):
    """校验检索词：非空字符串、1-120 字，去掉首尾空白。"""
    if not isinstance(query, str):
        raise ValueError("检索词必须是文字")
    text = query.strip()
    if not text or len(text) > MAX_QUERY_CHARS:
        raise ValueError(f"检索词必须是 1 到 {MAX_QUERY_CHARS} 个字")
    return text


def clamp_max_chars(value):
    """校验正文截断长度：1000-30000 的整数。"""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("正文长度必须是整数")
    if not MIN_MAX_CHARS <= value <= MAX_MAX_CHARS:
        raise ValueError(f"正文长度必须在 {MIN_MAX_CHARS} 到 {MAX_MAX_CHARS} 之间")
    return value


def _is_public_ip(ip):
    """判定一个 IP 是否可公开访问（排除内网/回环/链路本地/保留/云元数据）。"""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    # IPv4-mapped IPv6（如 ::ffff:127.0.0.1）必须按内层 IPv4 判定。
    mapped = getattr(addr, "ipv4_mapped", None)
    if mapped is not None:
        addr = mapped
    if not addr.is_global or addr.is_loopback or addr.is_link_local or addr.is_multicast:
        return False
    if addr.is_private or addr.is_reserved or addr.is_unspecified:
        return False
    return not any(addr in net for net in _BLOCKED_NETWORKS)


def validate_url(url):
    """校验 URL：只允许 http(s) 公网地址；非法抛 ValueError。返回原串。"""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("请提供网址")
    text = url.strip()
    parsed = urlsplit(text)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("只支持 http 或 https 网址")
    if parsed.username or parsed.password:
        raise ValueError("网址中不能带账号密码")
    host = parsed.hostname.lower()
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None:
        if not _is_public_ip(literal):
            raise ValueError("拒绝访问内网或本机地址")
        return text
    # 域名：解析出的每个 IP 都必须公网（挡 DNS 指向内网的投毒）。
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except (OSError, UnicodeError):
        raise ValueError("无法解析该网址的域名")
    addresses = [info[4][0] for info in infos if info and info[4]]
    if not addresses or not all(_is_public_ip(ip) for ip in addresses):
        raise ValueError("拒绝访问内网或本机地址")
    return text


def _session():
    """延迟导入 requests，便于无依赖环境导入本模块做纯逻辑测试。"""
    try:
        import requests
    except ImportError as exc:
        raise RuntimeError("缺少联网检索运行库（requests）。") from exc
    return requests.Session()


def _get(session, url, timeout=DEFAULT_TIMEOUT):
    """只读 GET；手动跟随重定向，每一跳都做 SSRF 校验。"""
    current = url
    for _ in range(4):  # 初始 + 最多 3 次重定向
        validate_url(current)
        response = session.get(
            current, timeout=timeout, allow_redirects=False,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
        )
        location = response.headers.get("Location")
        if response.status_code in (301, 302, 303, 307, 308) and location:
            current = urljoin(current, location)
            continue
        return response
    raise ValueError("网页重定向次数过多")


def parse_search_html(html):
    """从 Bing 结果页提取结构化条目。纯函数，便于单测。"""
    if not html:
        return []
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")
    results = []
    for node in soup.select("li.b_algo"):
        heading = node.select_one("h2 a")
        if not heading:
            continue
        title = heading.get_text(" ", strip=True)
        url = str(heading.get("href") or "").strip()
        if not title or not url.startswith(("http://", "https://")):
            continue
        caption = node.select_one(".b_caption p") or node.select_one("p")
        snippet = caption.get_text(" ", strip=True) if caption else ""
        results.append({"title": title, "url": url, "snippet": snippet[:400]})
        if len(results) >= MAX_RESULTS:
            break
    return results


def search(query):
    """联网检索（Bing 免 Key）。成功/失败都返回结构化 dict，不抛网络异常。"""
    try:
        text = clamp_query(query)
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "query": "", "results": []}
    try:
        session = _session()
    except RuntimeError as exc:
        return {"ok": False, "error": str(exc), "query": text, "results": []}
    query_url = BING_ENDPOINT + "?" + urlencode({"q": text})
    last_error = "未取得检索结果"
    for attempt in range(MAX_RETRIES + 1):
        try:
            response = _get(session, query_url, timeout=DEFAULT_TIMEOUT)
            if response.status_code != 200:
                last_error = f"检索服务返回 {response.status_code}"
            else:
                results = parse_search_html(response.text)
                if results:
                    return {
                        "ok": True, "engine": "bing", "query": text,
                        "count": len(results), "results": results,
                    }
                last_error = "检索服务未返回结果，请换个词重试"
        except (ValueError, RuntimeError) as exc:
            return {"ok": False, "error": str(exc), "query": text, "results": []}
        except Exception as exc:  # 网络抖动/超时
            last_error = f"检索失败：{type(exc).__name__}"
        if attempt < MAX_RETRIES:
            time.sleep(0.6 * (attempt + 1))
    return {"ok": False, "error": last_error, "query": text, "results": []}


def extract_text(html, max_chars=DEFAULT_MAX_CHARS):
    """从 HTML 提取正文纯文本。纯函数，便于单测。"""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "lxml")
    title_node = soup.find("title") or soup.find("h1")
    title = title_node.get_text(" ", strip=True) if title_node else ""
    for tag in soup(list(_DROP_TAGS)):
        tag.decompose()
    body = soup.body or soup
    text = body.get_text("\n", strip=True)
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    truncated = len(text) > max_chars
    if truncated:
        text = text[:max_chars]
    return {"title": title[:200], "text": text, "truncated": truncated}


def fetch(url, max_chars=DEFAULT_MAX_CHARS):
    """抓取网页正文（只读 GET）。SSRF/参数非法抛 ValueError，网络失败结构化降级。"""
    target = validate_url(url)
    limit = clamp_max_chars(max_chars)
    try:
        session = _session()
    except RuntimeError as exc:
        return {"ok": False, "url": target, "error": str(exc)}
    try:
        response = _get(session, target, timeout=DEFAULT_TIMEOUT)
        if response.status_code != 200:
            return {"ok": False, "url": target, "error": f"网页返回 {response.status_code}"}
    except (ValueError, RuntimeError):
        raise
    except Exception as exc:
        return {"ok": False, "url": target, "error": f"抓取失败：{type(exc).__name__}"}
    extracted = extract_text(response.text, limit)
    return {
        "ok": True, "url": target, "title": extracted["title"],
        "text": extracted["text"], "char_count": len(extracted["text"]),
        "truncated": extracted["truncated"],
    }
