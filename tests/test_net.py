import unittest
import urllib.request

from app import config as cfg, net


class NetPolicyTests(unittest.TestCase):
    def test_default_is_direct(self):
        self.assertEqual(cfg.DEFAULTS["ai"]["proxy"], "")
        self.assertEqual(net.normalize_proxy(""), "")
        self.assertEqual(net.normalize_proxy("direct"), "")

    def test_system_and_custom_proxy(self):
        self.assertEqual(net.normalize_proxy("system"), "system")
        self.assertEqual(
            net.normalize_proxy("127.0.0.1:7890"),
            "http://127.0.0.1:7890",
        )
        self.assertEqual(
            net.configured_proxy({"ai": {"proxy": "http://127.0.0.1:7890"}}),
            "http://127.0.0.1:7890",
        )

    def test_invalid_proxy_is_rejected(self):
        with self.assertRaises(ValueError):
            net.normalize_proxy("socks5://127.0.0.1:7890")

    def test_direct_opener_disables_automatic_proxy(self):
        opener = net.build_opener({"ai": {}})
        proxies = [
            handler.proxies for handler in opener.handlers
            if isinstance(handler, urllib.request.ProxyHandler)
        ]
        self.assertEqual(proxies, [])


if __name__ == "__main__":
    unittest.main()
