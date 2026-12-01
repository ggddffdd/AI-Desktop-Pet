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
- 依赖：requests（已声明）+ beautifulsoup4/bs4（v0.95.1 修复：此前误判为
  "已在包内"，它不是任何已声明包的依赖，这次补充显式声明到 requirements.txt）
  + lxml（由 python-docx/python-pptx 间接带入，确实不需要单独声明）。

所有网络失败降级为 structured ``{"ok": False, "error": ...}``，绝不谎报正常；
参数非法抛 ValueError（由 run_readonly_tool 统一转成可读提示）。
"""
from __future__ import annotations

import ipaddress
import re
import socket
import time
from urllib.parse import urlencode, urljoin, urlsplit

from requests.adapters import HTTPAdapter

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


def _parsed_and_resolved(url):
    """校验基础格式后，返回 (parsed, literal_ip_or_None, resolved_addresses)。

    resolved_addresses 只有域名场景才非空（IP 字面量场景不需要解析，就是
    它自己）；这是 validate_url() 和 _pin_first_ip() 共享的唯一一次 DNS
    解析入口——v0.92.0 之前的实现是两个函数各自独立调用 socket.getaddrinfo，
    两次解析之间仍有一个（更小但没有彻底消除的）rebinding 窗口，这里改成
    只解析一次，两个函数基于同一份结果做判断，没有残留窗口。
    """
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
        return parsed, literal, []
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except (OSError, UnicodeError):
        raise ValueError("无法解析该网址的域名")
    addresses = [info[4][0] for info in infos if info and info[4]]
    if not addresses:
        raise ValueError("无法解析该网址的域名")
    return parsed, None, addresses


def validate_url(url):
    """校验 URL：只允许 http(s) 公网地址；非法抛 ValueError。返回原串。"""
    text = url.strip() if isinstance(url, str) else url
    _parsed, literal, addresses = _parsed_and_resolved(url)
    if literal is not None:
        if not _is_public_ip(literal):
            raise ValueError("拒绝访问内网或本机地址")
    elif not all(_is_public_ip(ip) for ip in addresses):
        raise ValueError("拒绝访问内网或本机地址")
    return text


def _session():
    """延迟导入 requests，便于无依赖环境导入本模块做纯逻辑测试。"""
    try:
        import requests
    except ImportError as exc:
        raise RuntimeError("缺少联网检索运行库（requests）。") from exc
    return requests.Session()


def _pin_first_ip(url):
    """v0.92.0 修复 DNS Rebinding（TOCTOU）绕过：校验的 IP 和实际连接的 IP 是同一个。

    之前的做法是 validate_url() 校验域名解析出的 IP 全部是公网地址后，直接把
    原始域名交给 requests 发真实请求——但 requests 建连时会自己重新解析一次
    域名，和校验时隔着一个独立的 DNS 查询。攻击者控制一个短 TTL 域名，可以让
    两次解析返回不同结果：校验时给公网 IP 通过拦截，真正连接时切换成内网/
    回环/云元数据地址，SSRF 拦截形同虚设。

    这里和 validate_url() 共用同一次 _parsed_and_resolved() 解析结果（不是
    各自独立解析后再比对——那样两次解析之间仍有一个更小但没有彻底消除的
    竞态窗口），用这一次解析里的第一个已校验 IP 去真正建连。

    返回 (request_url, host_header)：
        request_url  —— 域名换成 IP 后的 URL，requests 应该连接这个地址
        host_header  —— 原始域名（+ 端口），要塞进 Host 头——既是对方服务器
                         虚拟主机路由的依据（裸 IP 的 Host 大概率 404），也是
                         _PinnedCertAdapter 做 TLS 证书域名校验的依据
    """
    parsed, literal, addresses = _parsed_and_resolved(url)
    if literal is not None:
        if not _is_public_ip(literal):
            raise ValueError("拒绝访问内网或本机地址")
        # IP 字面量场景没有 DNS 解析这一步，没有 rebinding 问题，原样返回。
        return url, parsed.hostname
    if not all(_is_public_ip(ip) for ip in addresses):
        raise ValueError("拒绝访问内网或本机地址")
    pinned_ip = addresses[0]
    netloc = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
    if parsed.port:
        netloc += f":{parsed.port}"
    pinned_url = parsed._replace(netloc=netloc).geturl()
    host_header = parsed.hostname if not parsed.port else f"{parsed.hostname}:{parsed.port}"
    return pinned_url, host_header


class _PinnedCertAdapter(HTTPAdapter):
    """连已固定的 IP，但按原始域名做 TLS 证书域名校验（urllib3 原生 assert_hostname）。

    v0.92.1 修复：v0.92.0 用的 requests-toolbelt ``HostHeaderSSLAdapter`` 在
    requests 2.32 / urllib3 2.x 组合下**实际不生效**——它只在 ``send()`` 里改
    ``poolmanager.connection_pool_kw``，而新 requests 的连接池早已按默认参数建好，
    于是 TLS 握手仍按连接地址（IP）校验证书，任何 https 抓取都报
    ``certificate is not valid for '<IP>'``。真网测试又把 SSLError 当"网络不可用"
    skip 掉，把这个回归掩盖成假绿。

    这里改用 urllib3 原生支持的 ``assert_hostname``：在 ``init_poolmanager`` /
    ``proxy_manager_for`` 建池时就把校验域名注入连接池（实测有效），而不是事后
    改 kwargs。它只影响"证书按哪个域名校验"，不改变 SNI 之外的任何连接行为，
    也不放宽校验——verify 仍走 requests 默认 CA 证书链。
    """

    def __init__(self, verify_hostname, **kwargs):
        self._verify_hostname = verify_hostname
        super().__init__(**kwargs)

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        pool_kwargs["assert_hostname"] = self._verify_hostname
        return super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)

    def proxy_manager_for(self, proxy, **proxy_kwargs):
        proxy_kwargs["assert_hostname"] = self._verify_hostname
        return super().proxy_manager_for(proxy, **proxy_kwargs)


def _mount_pinned_https_adapter(session, verify_hostname):
    """https 场景下挂上按原始域名校验证书的 adapter（见 _PinnedCertAdapter）。

    requests.Session.mount 按 URL 前缀匹配，而请求 URL 的域名已被换成 IP
    （见 _pin_first_ip），无法按域名前缀匹配；所以挂到通用前缀 "https://"
    覆盖默认 adapter。同一 session 的一次 _get 循环每跳只处理一个域名，
    每跳前重新挂载，安全。
    """
    session.mount("https://", _PinnedCertAdapter(verify_hostname))


def _get(session, url, timeout=DEFAULT_TIMEOUT):
    """只读 GET；手动跟随重定向，每一跳都做 SSRF 校验 + IP 固定（防 DNS rebinding）。"""
    current = url
    for _ in range(4):  # 初始 + 最多 3 次重定向
        # pinned_url 里的域名已经换成了与 SSRF 校验同一次解析得到的 IP；
        # host_header 是原始域名（+ 端口），既用于服务器端虚拟主机路由，也是
        # _PinnedCertAdapter 做 TLS 证书域名校验的依据（见下方 mount 调用）。
        pinned_url, host_header = _pin_first_ip(current)
        headers = {
            "User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Host": host_header,
        }
        if urlsplit(pinned_url).scheme == "https":
            # 证书校验域名取原始 URL 的 hostname（纯域名、无端口、IPv6 无括号），
            # 与 TLS 证书里的 CN/SAN 对齐；不能用 pinned_url（那已是 IP）。
            verify_hostname = urlsplit(current).hostname
            _mount_pinned_https_adapter(session, verify_hostname)
        response = session.get(
            pinned_url, timeout=timeout, allow_redirects=False, headers=headers,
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
