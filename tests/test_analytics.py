"""Unit tests for SQLite storage, outage state machine, and analytics aggregation."""

from datetime import timedelta, timezone
import unittest
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from netmon.analytics import build_report_summary
from netmon.storage import PingSampleRecord, SpeedTestRecord, Storage


def _warsaw_tz():
    try:
        return ZoneInfo("Europe/Warsaw")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=1), name="Europe/Warsaw")


class TestStorageAndAnalytics(unittest.TestCase):
    def setUp(self) -> None:
        self.storage = Storage(":memory:")
        self.tz = _warsaw_tz()

    def tearDown(self) -> None:
        self.storage.close()

    def _sample(self, ts: int, status: str = "up", ping: float | None = 15.0, dns_ms: float | None = 12.0) -> PingSampleRecord:
        gw_up = status != "local_down"
        ext_up = status == "up"
        return PingSampleRecord(
            ts=ts,
            status=status,
            gateway_ip="192.168.1.1",
            gateway_up=gw_up,
            gateway_rtt_ms=2.0 if gw_up else None,
            gateway_loss_pct=0.0 if gw_up else 100.0,
            ext_up=ext_up,
            ext_rtt_min_ms=(ping - 2.0) if (ext_up and ping) else None,
            ext_rtt_avg_ms=ping if ext_up else None,
            ext_rtt_max_ms=(ping + 3.0) if (ext_up and ping) else None,
            ext_jitter_ms=1.5 if ext_up else None,
            ext_loss_pct=0.0 if ext_up else 100.0,
            dns_ok=ext_up and dns_ms is not None,
            dns_ms=dns_ms if ext_up else None,
            targets={},
        )

    def test_outage_state_machine_and_escalation(self) -> None:
        self.assertIsNone(self.storage.update_outage_state(1000, "up"))
        self.assertIsNone(self.storage.update_outage_state(1060, "isp_down"))
        open_o = self.storage.get_open_outage()
        self.assertIsNotNone(open_o)
        self.assertEqual(open_o.cause, "isp")

        # Escalates to local if gateway drops while already down
        self.storage.update_outage_state(1120, "local_down")
        open_o = self.storage.get_open_outage()
        self.assertEqual(open_o.cause, "local")

        closed = self.storage.update_outage_state(1420, "up")
        self.assertIsNotNone(closed)
        self.assertEqual(closed.start_ts, 1060)
        self.assertEqual(closed.end_ts, 1420)
        self.assertEqual(closed.cause, "local")
        self.assertIsNone(self.storage.get_open_outage())

    def test_24h_summary_and_retention(self) -> None:
        end_ts = 1_796_331_600  # arbitrary epoch
        for i in range(10):
            ts = end_ts - (9 - i) * 60
            st = "isp_down" if i in (4, 5) else "up"
            rec = self._sample(ts, status=st, ping=10.0 + i, dns_ms=11.0 + i)
            self.storage.insert_ping_sample(rec)
            self.storage.update_outage_state(ts, st)

        self.storage.insert_speed_test(
            SpeedTestRecord(
                ts=end_ts - 3600,
                ok=True,
                download_mbps=250.0,
                upload_mbps=50.0,
                latency_ms=14.0,
                colo="WAW",
                public_ip="1.2.3.4",
            )
        )
        self.storage.insert_speed_test(
            SpeedTestRecord(
                ts=end_ts - 1800,
                ok=True,
                download_mbps=350.0,
                upload_mbps=60.0,
                latency_ms=12.0,
                colo="WAW",
                public_ip="1.2.3.4",
            )
        )
        self.storage.record_public_ip(end_ts - 3600, "1.2.3.4", "WAW")

        summary = build_report_summary(self.storage, end_ts, self.tz)
        self.assertEqual(summary.probe_count, 10)
        self.assertEqual(summary.internet_uptime_pct, 80.0)
        self.assertEqual(summary.local_uptime_pct, 100.0)
        self.assertEqual(len(summary.outages), 1)
        self.assertEqual(summary.outages[0].cause, "isp")
        self.assertEqual(summary.speed_count, 2)
        self.assertEqual(summary.down_avg_mbps, 300.0)
        self.assertEqual(summary.up_avg_mbps, 55.0)
        self.assertEqual(summary.current_ip, "1.2.3.4")

        # Retention pruning keeps recent samples and drops ancient ones
        old_rec = self._sample(end_ts - 100 * 86400, status="up")
        self.storage.insert_ping_sample(old_rec)
        deleted = self.storage.prune_old_data(end_ts, retention_days=90)
        self.assertGreaterEqual(deleted, 1)


if __name__ == "__main__":
    unittest.main()
