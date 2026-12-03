"""Unit tests for ping parsing and connectivity classification."""

import unittest

try:
    from netmon.probes import classify_probe_status, parse_default_route_interface, parse_ping_output
    HAS_PROBES_DEPS = True
except ModuleNotFoundError:
    HAS_PROBES_DEPS = False


@unittest.skipUnless(HAS_PROBES_DEPS, "httpx not installed in this environment")
class TestProbes(unittest.TestCase):
    def test_parse_linux_ping_success(self) -> None:
        sample = """PING 1.1.1.1 (1.1.1.1) 56(84) bytes of data.
64 bytes from 1.1.1.1: icmp_seq=1 ttl=64 time=4.16 ms
64 bytes from 1.1.1.1: icmp_seq=2 ttl=64 time=7.26 ms
64 bytes from 1.1.1.1: icmp_seq=3 ttl=64 time=6.09 ms

--- 1.1.1.1 ping statistics ---
3 packets transmitted, 3 received, 0% packet loss, time 401ms
rtt min/avg/max/mdev = 4.161/5.836/7.256/1.276 ms
"""
        res = parse_ping_output("1.1.1.1", sample, count=3)
        self.assertTrue(res.up)
        self.assertEqual(res.transmitted, 3)
        self.assertEqual(res.received, 3)
        self.assertEqual(res.loss_pct, 0.0)
        self.assertEqual(res.rtt_min_ms, 4.16)
        self.assertEqual(res.rtt_avg_ms, 5.84)
        self.assertEqual(res.rtt_max_ms, 7.26)
        # |7.26 - 4.16| = 3.10, |6.09 - 7.26| = 1.17 -> mean = 2.135 -> float rounds to 2.13
        self.assertAlmostEqual(res.jitter_ms or 0.0, 2.13, places=2)

    def test_parse_linux_ping_total_loss(self) -> None:
        sample = """PING 8.8.8.8 (8.8.8.8) 56(84) bytes of data.

--- 8.8.8.8 ping statistics ---
4 packets transmitted, 0 received, 100% packet loss, time 3064ms
"""
        res = parse_ping_output("8.8.8.8", sample, count=4)
        self.assertFalse(res.up)
        self.assertEqual(res.received, 0)
        self.assertEqual(res.loss_pct, 100.0)
        self.assertIsNone(res.rtt_avg_ms)
        self.assertIsNone(res.jitter_ms)

    def test_classify_probe_status(self) -> None:
        self.assertEqual(classify_probe_status(gateway_up=True, ext_up=True), "up")
        self.assertEqual(classify_probe_status(gateway_up=False, ext_up=True), "up")
        self.assertEqual(classify_probe_status(gateway_up=True, ext_up=False), "isp_down")
        self.assertEqual(classify_probe_status(gateway_up=False, ext_up=False), "local_down")

    def test_parse_default_route_interface(self) -> None:
        dual = (
            "default via 192.168.1.1 dev wlan0 proto dhcp src 192.168.1.17 metric 600 \n"
            "default via 192.168.1.1 dev eth0 proto dhcp src 192.168.1.23 metric 100 \n"
        )
        self.assertEqual(parse_default_route_interface(dual), "eth0 (Ethernet, 192.168.1.23)")

        wifi_only = "default via 192.168.1.1 dev wlan0 proto dhcp src 192.168.1.17 metric 600\n"
        self.assertEqual(parse_default_route_interface(wifi_only), "wlan0 (Wi-Fi, 192.168.1.17)")

        self.assertIsNone(parse_default_route_interface(""))


if __name__ == "__main__":
    unittest.main()
