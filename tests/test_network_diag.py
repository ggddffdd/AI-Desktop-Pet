# -*- coding: utf-8 -*-
"""v0.54.0 网络诊断只读工具判据。

纯函数部分（解析/校验/降级）用注入确定性验证；真系统调用部分（ping / getaddrinfo）
用真库验证，不能只靠 mock（沙箱环境若命令不可用则如实跳过，不伪造通过）。
"""
import socket
import unittest
from unittest import mock

from app import ai_client, network_diag


EN_PING = b"""Pinging 223.5.5.5 with 32 bytes of data:
Reply from 223.5.5.5: bytes=32 time=12ms TTL=64
Reply from 223.5.5.5: bytes=32 time=14ms TTL=64

Ping statistics for 223.5.5.5:
    Packets: Sent = 4, Received = 4, Lost = 0 (0% loss),
Approximate round trip times in milli-seconds:
    Minimum = 12ms, Maximum = 14ms, Average = 13ms"""

CN_PING = """正在 Ping 223.5.5.5 具有 32 字节的数据:
来自 223.5.5.5 的回复: 字节=32 时间=12ms TTL=64

223.5.5.5 的 Ping 统计信息:
    数据包: 已发送 = 4，已接收 = 3，丢失 = 1 (25% 丢失)，
往返行程的估计时间(以毫秒为单位):
    最短 = 12ms，最长 = 13ms，平均 = 12ms""".encode("gbk", errors="replace")

GATEWAY_OUT = """Windows IP Configuration

Ethernet adapter Ethernet:

   Default Gateway . . . . . . . . . : 192.168.1.1
""".encode("gbk", errors="replace")

TRACERT_OUT = """Tracing route to 223.5.5.5 over a maximum of 30 hops

  1     1 ms    <1 ms     1 ms  192.168.1.1
  2     5 ms     4 ms     4 ms  10.0.0.1
  3    12 ms    11 ms    12 ms  223.5.5.5

Trace complete.""".encode("gbk", errors="replace")


class ParseTests(unittest.TestCase):
    def test_parse_english_ping(self):
        r = network_diag.parse_ping_output(EN_PING, "223.5.5.5")
        self.assertTrue(r["available"])
        self.assertEqual(r["sent"], 4)
        self.assertEqual(r["received"], 4)
        self.assertEqual(r["loss_percent"], 0)
        self.assertEqual(r["avg_rtt_ms"], 13)
        self.assertTrue(r["reachable"])

    def test_parse_chinese_ping_with_loss(self):
        r = network_diag.parse_ping_output(CN_PING, "223.5.5.5")
        self.assertTrue(r["available"])
        self.assertEqual(r["received"], 3)
        self.assertEqual(r["loss_percent"], 25)
        self.assertEqual(r["avg_rtt_ms"], 12)
        self.assertTrue(r["reachable"])

    def test_parse_ping_total_loss_not_reachable(self):
        text = b"Packets: Sent = 4, Received = 0, Lost = 4 (100% loss),"
        r = network_diag.parse_ping_output(text)
        self.assertTrue(r["available"])
        self.assertEqual(r["loss_percent"], 100)
        self.assertFalse(r["reachable"])

    def test_parse_ping_garbage_is_unavailable(self):
        r = network_diag.parse_ping_output(b"some random noise")
        self.assertFalse(r["available"])
        self.assertIn("reason", r)

    def test_parse_gateway_ok_and_missing(self):
        self.assertEqual(network_diag.parse_gateway(GATEWAY_OUT), "192.168.1.1")
        self.assertIsNone(network_diag.parse_gateway(b"no gateway here"))

    def test_parse_gateway_rejects_invalid_ip(self):
        out = b"Default Gateway : 999.1.1.1"
        self.assertIsNone(network_diag.parse_gateway(out))

    def test_parse_tracert_hops(self):
        self.assertEqual(network_diag.parse_tracert_hops(TRACERT_OUT), 3)
        self.assertIsNone(network_diag.parse_tracert_hops(b"nothing"))


class ValidateChecksTests(unittest.TestCase):
    def test_default_is_connectivity_and_dns(self):
        self.assertEqual(network_diag.validate_checks(None),
                         ["connectivity", "dns"])

    def test_accepts_whitelist_subset(self):
        self.assertEqual(network_diag.validate_checks(["dns", "route"]),
                         ["dns", "route"])

    def test_dedupes(self):
        self.assertEqual(network_diag.validate_checks(["dns", "dns"]), ["dns"])

    def test_rejects_unknown_check(self):
        with self.assertRaises(ValueError):
            network_diag.validate_checks(["ping_google"])

    def test_rejects_empty_and_wrong_type(self):
        with self.assertRaises(ValueError):
            network_diag.validate_checks([])
        with self.assertRaises(ValueError):
            network_diag.validate_checks(123)


class DegradeTests(unittest.TestCase):
    def test_ping_command_failure_degrades(self):
        def boom(cmd, timeout):
            raise OSError("no ping")
        result = network_diag.ping("223.5.5.5", runner=boom)
        self.assertFalse(result["available"])
        self.assertIn("无法执行", result["reason"])

    def test_ping_timeout_degrades(self):
        import subprocess
        def timeout(cmd, t):
            raise subprocess.TimeoutExpired(cmd, t)
        result = network_diag.ping("223.5.5.5", runner=timeout)
        self.assertFalse(result["available"])

    def test_dns_resolver_failure_degrades(self):
        def boom(host, port):
            raise socket.gaierror("fail")
        result = network_diag.dns_resolve("www.baidu.com", resolver=boom)
        self.assertFalse(result["available"])
        self.assertEqual(result["domain"], "www.baidu.com")

    def test_dns_resolver_success_measures_time(self):
        def fake(host, port):
            return [(2, 1, 6, "", ("1.2.3.4", 0))]
        result = network_diag.dns_resolve("www.baidu.com", resolver=fake)
        self.assertTrue(result["available"])
        self.assertTrue(result["resolved"])
        self.assertGreaterEqual(result["elapsed_ms"], 0)
        self.assertEqual(result["addresses"], ["1.2.3.4"])

    def test_tracert_failure_degrades(self):
        result = network_diag.tracert("223.5.5.5", runner=lambda c, t: (b"", b"", 1))
        self.assertFalse(result["available"])

    def test_ports_filters_non_listen_and_hides_peer(self):
        class L:
            def __init__(self, port):
                self.port = port
        class C:
            def __init__(self, status, port, pid):
                self.status = status
                self.laddr = L(port)
                self.raddr = None
                self.pid = pid
        snap = [
            C("LISTEN", 80, 0),
            C("LISTEN", 443, 0),
            C("ESTABLISHED", 5555, 0),
        ]
        result = network_diag.listening_ports(snapshot=snap)
        self.assertTrue(result["available"])
        self.assertEqual(result["count"], 2)
        self.assertEqual([x["port"] for x in result["listening"]], [80, 443])
        self.assertTrue(all("peer" not in x and "raddr" not in x
                            for x in result["listening"]))


class DispatchTests(unittest.TestCase):
    def test_network_diagnose_is_readonly_and_registered(self):
        names = {s["function"]["name"] for s in ai_client._READONLY_TOOLS}
        self.assertIn("network_diagnose", names)
        self.assertNotIn("network_diagnose", ai_client.SIDE_EFFECT_TOOLS)
        self.assertEqual(ai_client.tool_label("network_diagnose"), "网络诊断")

    def test_dispatch_uses_diagnose(self):
        sentinel = {"checks": ["dns"]}
        with mock.patch.object(network_diag, "diagnose", return_value=sentinel) as m:
            result = ai_client.run_readonly_tool("network_diagnose", {"checks": ["dns"]})
        self.assertEqual(result, sentinel)
        m.assert_called_once_with(["dns"])

    def test_dispatch_rejects_bad_arg_type(self):
        with self.assertRaises(ValueError):
            ai_client.run_readonly_tool("network_diagnose", ["dns"])

    def test_diagnose_never_reports_unmeasured_as_normal(self):
        def fake_runner(cmd, timeout):
            return b"", b"", 1
        report = network_diag.diagnose(["connectivity"], _runner=fake_runner)
        self.assertIn("connectivity", report)
        self.assertFalse(report["connectivity"]["gateway_ping"].get("reachable", False))
        self.assertFalse(report["connectivity"]["public_ping"].get("reachable", False))
        self.assertTrue(report["evidence"])

    def test_targets_are_fixed_constants(self):
        # 目标写死，调用方传 host 会被拒（validate 白名单里没有 host 参数）。
        self.assertEqual(network_diag.PUBLIC_IP, "223.5.5.5")
        self.assertEqual(network_diag.PUBLIC_DOMAIN, "www.baidu.com")
        with self.assertRaises(ValueError):
            network_diag.validate_checks(["connectivity", "evil-host"])


class RealSystemTests(unittest.TestCase):
    """真库测试：涉及 ping / getaddrinfo 的调用必须验证真系统行为。"""

    def test_real_dns_resolve(self):
        result = network_diag.dns_resolve("www.baidu.com")
        # 测试机无外网时允许 unavailable，但绝不能编造成功。
        if result["available"]:
            self.assertTrue(result["resolved"])
            self.assertGreaterEqual(result["elapsed_ms"], 0)
        else:
            self.assertIn("reason", result)

    @unittest.skipUnless(network_diag.socket is not None, "no socket")
    def test_real_ping_public_ip(self):
        result = network_diag.ping("223.5.5.5")
        self.assertIn("available", result)
        if result["available"]:
            self.assertIn(result["loss_percent"], range(0, 101))
            self.assertIsInstance(result["reachable"], bool)


if __name__ == "__main__":
    unittest.main()
