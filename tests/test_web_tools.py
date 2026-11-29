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
            self.skipTest(f"检索服务不可用：{search.get('error')}")
        self.assertGreater(search["count"], 0)
        self.assertTrue(all(r["url"].startswith(("http://", "https://")) for r in search["results"]))

        fetched = web_tools.fetch("https://www.python.org/", max_chars=1000)
        if not fetched["ok"]:
            self.skipTest(f"抓取服务不可用：{fetched.get('error')}")
        self.assertTrue(fetched["title"])
        self.assertGreater(len(fetched["text"]), 100)
        self.assertLessEqual(len(fetched["text"]), 1000)


if __name__ == "__main__":
    unittest.main()
