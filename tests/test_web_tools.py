"""v0.80.0 联网检索与正文抓取测试：SSRF 拦截 + 解析 + 截断 + 真网。

纯逻辑判据以 mock 为主（解析/截断），SSRF 拦截直接调纯函数；
真网检索/抓取单独一条，网络不可用时跳过而非编造通过。
"""
import os
import unittest

from app import web_tools


class WebToolsSafetyTests(unittest.TestCase):
    """SSRF 与参数校验——安全第一，改坏必红。"""

    def test_blocked_internal_addresses(self):
        # 回环/内网/链路本地/云元数据/元数据 DNS 投毒都必须拦。
        for url in (
            "http://127.0.0.1", "http://127.0.0.1:8080/x", "http://localhost",
            "http://localhost/a", "http://192.168.1.1", "http://10.0.0.1",
            "http://172.16.5.4", "http://169.254.169.254/latest/meta-data",
            "http://[::1]/", "http://0.0.0.0/", "http://100.100.100.200/",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                web_tools.validate_url(url)

    def test_blocked_non_http_schemes(self):
        for url in ("file:///etc/passwd", "ftp://example.com", "gopher://x", "javascript:alert(1)"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                web_tools.validate_url(url)

    def test_blocked_credentials_in_url(self):
        with self.assertRaises(ValueError):
            web_tools.validate_url("https://user:pass@example.com/path")

    def test_public_urls_allowed(self):
        for url in ("https://www.baidu.com", "https://www.python.org/", "http://example.com"):
            self.assertEqual(web_tools.validate_url(url), url)

    def test_ipv4_mapped_ipv6_blocked(self):
        # ::ffff:127.0.0.1 是回环的 IPv4-mapped IPv6，必须按内层 IPv4 拦。
        self.assertFalse(web_tools._is_public_ip("::ffff:127.0.0.1"))

    def test_pin_first_ip_rejects_internal_literal(self):
        # v0.92.0：_pin_first_ip 对 IP 字面量场景的拒绝逻辑要和 validate_url 一致。
        for url in ("http://127.0.0.1/", "http://192.168.1.1/", "http://169.254.169.254/"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                web_tools._pin_first_ip(url)

    def test_pin_first_ip_literal_passthrough(self):
        # IP 字面量场景没有 DNS 解析，没有 rebinding 问题，URL 原样返回。
        pinned_url, host_header = web_tools._pin_first_ip("https://93.184.216.34/path")
        self.assertEqual(pinned_url, "https://93.184.216.34/path")
        self.assertEqual(host_header, "93.184.216.34")

    def test_pin_first_ip_and_validate_url_agree_on_rejection(self):
        # v0.92.0 核心判据：validate_url（早期参数校验）和 _pin_first_ip（真正
        # 建连前的最终校验）必须对同样输入做出一致的放行/拒绝判断——否则两者
        # 分裂就重新制造了一个可被利用的不一致窗口。
        cases = ["http://127.0.0.1/", "not a url", "ftp://x", "https://93.184.216.34/"]
        for url in cases:
            with self.subTest(url=url):
                validate_raised = False
                pin_raised = False
                try:
                    web_tools.validate_url(url)
                except ValueError:
                    validate_raised = True
                try:
                    web_tools._pin_first_ip(url)
                except ValueError:
                    pin_raised = True
                self.assertEqual(validate_raised, pin_raised)

    def test_pin_first_ip_rejects_dns_resolved_internal(self):
        """DNS 解析结果里出现内网 IP 时，_pin_first_ip 必须自己拦下来。

        为什么单独补这条：`validate_url` 和 `_pin_first_ip` 用的是同一个
        `_parsed_and_resolved`，所以把 `_pin_first_ip` 里那段
        `if not all(_is_public_ip(ip) ...)` 删掉时，外层 `validate_url` 早就拦住了，
        `test_pin_first_ip_and_validate_url_agree_on_rejection` 照样一致、照样绿——
        变异打不中。这条直接把 DNS 打桩成返回内网地址，绕过外层，验证内层独立生效。
        """
        from unittest import mock

        fake = [(2, 1, 6, "", ("10.0.0.5", 443))]
        with mock.patch.object(web_tools.socket, "getaddrinfo", return_value=fake):
            with self.assertRaises(ValueError):
                web_tools._pin_first_ip("https://evil.example.com/")

    def test_pin_first_ip_uses_single_resolution(self):
        # v0.92.0 核心判据：_pin_first_ip 只调用一次 socket.getaddrinfo，不是
        # 自己独立解析一次再和 validate_url 的解析结果比对——两次独立解析之间
        # 仍会留下一个（更小但没有彻底消除的）DNS rebinding 窗口。
        from unittest import mock

        calls = []
        real_getaddrinfo = web_tools.socket.getaddrinfo

        def counting_getaddrinfo(*args, **kwargs):
            calls.append(args)
            return real_getaddrinfo(*args, **kwargs)

        with mock.patch.object(web_tools.socket, "getaddrinfo", side_effect=counting_getaddrinfo):
            try:
                web_tools._pin_first_ip("https://www.python.org/")
            except ValueError as exc:
                self.skipTest(f"网络不可用：{exc}")
        self.assertEqual(len(calls), 1)

    def test_pinned_adapter_injects_assert_hostname(self):
        # v0.92.1 核心判据（离线，不依赖网络）：_PinnedCertAdapter 必须在建池时
        # 把 verify_hostname 注入 urllib3 连接池的 assert_hostname——这是修复
        # "连 IP 但按域名校验证书"的关键。v0.92.0 用 requests-toolbelt 的
        # HostHeaderSSLAdapter 在 send() 里改 kwargs，新版 requests 下不生效，
        # 导致所有 https 抓取 SSL 失败。改回失效写法这条必须翻红。
        from unittest import mock

        adapter = web_tools._PinnedCertAdapter("www.python.org")
        with mock.patch.object(
            web_tools.HTTPAdapter, "init_poolmanager", return_value="POOL"
        ) as parent_init:
            result = adapter.init_poolmanager(10, 10, block=False)
        self.assertEqual(result, "POOL")
        self.assertEqual(parent_init.call_args.kwargs.get("assert_hostname"), "www.python.org")

        # 代理路径同样要注入，否则走代理时证书校验又退回按 IP。
        with mock.patch.object(
            web_tools.HTTPAdapter, "proxy_manager_for", return_value="PROXY"
        ) as parent_proxy:
            proxy_result = adapter.proxy_manager_for("http://proxy:8080")
        self.assertEqual(proxy_result, "PROXY")
        self.assertEqual(parent_proxy.call_args.kwargs.get("assert_hostname"), "www.python.org")

    def test_mount_uses_native_adapter_not_toolbelt(self):
        # 守卫：_get 挂的必须是本次自实现的原生 adapter，不能回退到已证实失效的
        # requests-toolbelt HostHeaderSSLAdapter。
        import inspect
        src = inspect.getsource(web_tools._mount_pinned_https_adapter)
        self.assertIn("_PinnedCertAdapter", src)
        self.assertNotIn("requests_toolbelt", src)

    def test_query_clamp(self):
        self.assertEqual(web_tools.clamp_query("  python  "), "python")
        for bad in ("", "   ", 123, "x" * 121):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                web_tools.clamp_query(bad)

    def test_max_chars_clamp(self):
        self.assertEqual(web_tools.clamp_max_chars(5000), 5000)
        for bad in (True, 999, 30001, "5000", 30.5):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                web_tools.clamp_max_chars(bad)


class WebToolsParsingTests(unittest.TestCase):
    """解析与正文提取——纯函数，不碰网络。"""

    SAMPLE_BING = """
    <html><body>
      <li class="b_algo"><h2><a href="https://www.python.org/">Welcome to Python</a></h2>
        <div class="b_caption"><p>The Python programming language.</p></div></li>
      <li class="b_algo"><h2><a href="https://docs.python.org/">Python Docs</a></h2>
        <p>Official documentation.</p></li>
      <li class="b_algo"><h2><a href="/relative/path">Relative</a></h2></li>
    </body></html>
    """

    def test_parse_search_html(self):
        results = web_tools.parse_search_html(self.SAMPLE_BING)
        self.assertEqual(len(results), 2)  # 相对链接被过滤
        self.assertEqual(results[0]["title"], "Welcome to Python")
        self.assertEqual(results[0]["url"], "https://www.python.org/")
        self.assertEqual(results[0]["snippet"], "The Python programming language.")
        self.assertEqual(results[1]["snippet"], "Official documentation.")

    def test_parse_empty_html(self):
        self.assertEqual(web_tools.parse_search_html(""), [])
        self.assertEqual(web_tools.parse_search_html(None), [])

    def test_extract_text_strips_noise(self):
        html = """
        <html><head><title>Test Page</title><style>.x{color:red}</style></head>
        <body><nav>nav noise</nav><h1>Hello</h1><p>Real content here.</p>
        <script>alert(1)</script><footer>footer noise</footer></body></html>
        """
        out = web_tools.extract_text(html, max_chars=1000)
        self.assertEqual(out["title"], "Test Page")
        self.assertIn("Hello", out["text"])
        self.assertIn("Real content here.", out["text"])
        self.assertNotIn("nav noise", out["text"])
        self.assertNotIn("footer noise", out["text"])
        self.assertNotIn("alert(1)", out["text"])
        self.assertFalse(out["truncated"])

    def test_extract_text_truncates(self):
        html = "<html><body><p>" + ("内容" * 2000) + "</p></body></html>"
        out = web_tools.extract_text(html, max_chars=1000)
        self.assertTrue(out["truncated"])
        self.assertEqual(len(out["text"]), 1000)

    def test_search_error_never_raises(self):
        # 网络异常必须结构化降级，绝不把异常抛给模型或谎报成功。
        from unittest import mock

        with mock.patch.object(web_tools, "_session", side_effect=RuntimeError("no net")):
            result = web_tools.search("python")
            fetched = web_tools.fetch("https://www.python.org/")
        self.assertFalse(result["ok"])
        self.assertIn("error", result)
        self.assertEqual(result["results"], [])
        self.assertFalse(fetched["ok"])
        self.assertIn("error", fetched)


class WebToolsLiveTests(unittest.TestCase):
    """真网验证：网络不可达时跳过，不编造通过。"""

    def test_live_search_and_fetch(self):
        if os.environ.get("AI_DESKTOP_PET_SKIP_LIVE_NET"):
            self.skipTest("用户禁用真网测试")
        try:
            search = web_tools.search("python")
        except Exception as exc:
            self.skipTest(f"网络不可用：{type(exc).__name__}")
        if not search["ok"]:
            err = str(search.get("error") or "")
            # v0.92.1：SSL 错误是代码回归（adapter 失效）不是"网络不可用"，必须 fail。
            if "SSL" in err or "证书" in err:
                self.fail(f"检索的 HTTPS 证书校验被破坏：{err}")
            self.skipTest(f"检索服务不可用：{err}")
        self.assertGreater(search["count"], 0)
        self.assertTrue(all(r["url"].startswith(("http://", "https://")) for r in search["results"]))

        fetched = web_tools.fetch("https://www.python.org/", max_chars=1000)
        if not fetched["ok"]:
            err = str(fetched.get("error") or "")
            if "SSL" in err or "证书" in err:
                self.fail(f"抓取的 HTTPS 证书校验被破坏：{err}")
            self.skipTest(f"抓取服务不可用：{err}")
        self.assertTrue(fetched["title"])
        self.assertGreater(len(fetched["text"]), 100)
        self.assertLessEqual(len(fetched["text"]), 1000)

    def test_live_fetch_https_cert_validation_still_works(self):
        # v0.92.1：https 走"连已固定 IP、按原始域名校验证书"（_PinnedCertAdapter
        # 用 urllib3 原生 assert_hostname）。这里真机验证 TLS 证书校验没被破坏：
        # 对真实 https 站点请求必须成功，不能报 SSL 错误或静默跳过校验。
        #
        # 假绿教训（v0.92.0）：原来 max_chars=500 < MIN_MAX_CHARS=1000，fetch 抛
        # ValueError 被 except 当成"网络不可用"skip，这条判据从未真正跑到 HTTPS，
        # 于是 requests-toolbelt adapter 失效导致全站 SSLError 的回归被掩盖成假绿。
        # 现在：参数合法化；只有"明确的网络不可达"才 skip，SSL/证书错误一律 fail。
        if os.environ.get("AI_DESKTOP_PET_SKIP_LIVE_NET"):
            self.skipTest("用户禁用真网测试")
        try:
            fetched = web_tools.fetch("https://www.python.org/", max_chars=1000)
        except Exception as exc:
            # ValueError=参数/代码错误，绝不能当网络不可用 skip。
            if isinstance(exc, ValueError):
                self.fail(f"fetch 抛 ValueError（参数或代码错误，非网络问题）：{exc}")
            self.skipTest(f"网络不可用：{type(exc).__name__}")
        if not fetched["ok"]:
            err = str(fetched.get("error") or "")
            if "SSL" in err or "证书" in err:
                self.fail(f"https 证书校验被 DNS rebinding 修复破坏：{err}")
            self.skipTest(f"网络服务不可用：{err}")
        self.assertTrue(fetched["title"])
        self.assertGreater(len(fetched.get("text", "")), 100)


if __name__ == "__main__":
    unittest.main()
