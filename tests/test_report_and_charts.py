"""Unit tests for HTML report formatting, overflow handling, and Matplotlib chart rendering."""

import tempfile
import unittest
from datetime import timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from netmon.analytics import build_report_summary
from netmon.report import format_daily_caption, format_outage_recovery_message, format_status_message, visible_len
from netmon.storage import PingSampleRecord, Storage

try:
    from netmon.charts import render_report_charts
    from netmon.service import generate_sample_database

    HAS_CHART_DEPS = True
except ModuleNotFoundError:
    HAS_CHART_DEPS = False


def _warsaw_tz():
    try:
        return ZoneInfo("Europe/Warsaw")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=1), name="Europe/Warsaw")


class TestReportFormatting(unittest.TestCase):
    def setUp(self) -> None:
        self.storage = Storage(":memory:")
        self.tz = _warsaw_tz()

    def tearDown(self) -> None:
        self.storage.close()

    def test_caption_overflow_stays_within_telegram_limit(self) -> None:
        now_ts = 1_796_331_600
        # Create 35 distinct outages to force overflow beyond 1024 chars
        for idx in range(35):
            s = now_ts - (idx + 1) * 1800
            self.storage._conn.execute(
                "INSERT INTO outages (start_ts, end_ts, cause, notified) VALUES (?, ?, 'isp', 1)",
                (s, s + 120),
            )
        self.storage.insert_ping_sample(
            PingSampleRecord(
                ts=now_ts - 60,
                status="up",
                gateway_ip="192.168.1.1",
                gateway_up=True,
                gateway_rtt_ms=2.0,
                gateway_loss_pct=0.0,
                ext_up=True,
                ext_rtt_min_ms=10.0,
                ext_rtt_avg_ms=12.0,
                ext_rtt_max_ms=15.0,
                ext_jitter_ms=1.1,
                ext_loss_pct=0.0,
                dns_ok=True,
                dns_ms=11.0,
                targets={},
            )
        )
        summary = build_report_summary(self.storage, now_ts, self.tz)
        caption, overflow = format_daily_caption(summary, self.tz)
        self.assertLessEqual(visible_len(caption), 1024)
        self.assertIsNotNone(overflow)
        self.assertIn("Полный список обрывов", overflow or "")

    def test_recovery_alert_format(self) -> None:
        msg = format_outage_recovery_message("isp", 1_796_330_000, 1_796_330_420, self.tz)
        self.assertIn("Связь восстановлена", msg)
        self.assertIn("провайдер", msg)
        self.assertIn("7 мин", msg)

    def test_status_message_includes_active_interface(self) -> None:
        now_ts = 1_796_331_600
        self.storage.insert_ping_sample(
            PingSampleRecord(
                ts=now_ts - 30,
                status="up",
                gateway_ip="192.168.1.1",
                gateway_up=True,
                gateway_rtt_ms=0.6,
                gateway_loss_pct=0.0,
                ext_up=True,
                ext_rtt_min_ms=2.0,
                ext_rtt_avg_ms=2.3,
                ext_rtt_max_ms=2.8,
                ext_jitter_ms=0.3,
                ext_loss_pct=0.0,
                dns_ok=True,
                dns_ms=4.1,
                targets={},
            )
        )
        summary = build_report_summary(self.storage, now_ts, self.tz)
        latest_ping = dict(self.storage.get_latest_ping_sample())
        msg = format_status_message(summary, latest_ping, None, self.tz, active_iface="eth0 (Ethernet, 192.168.1.23)")
        self.assertIn("<b>Интерфейс:</b> eth0 (Ethernet, 192.168.1.23)", msg)


@unittest.skipUnless(HAS_CHART_DEPS, "matplotlib/httpx not installed in this environment")
class TestCharts(unittest.TestCase):
    def setUp(self) -> None:
        self.tz = _warsaw_tz()

    def test_render_full_7day_charts(self) -> None:
        storage = Storage(":memory:")
        try:
            now_ts = 1_796_331_600
            generate_sample_database(storage, now_ts)
            summary = build_report_summary(storage, now_ts, self.tz)
            with tempfile.TemporaryDirectory() as tmpdir:
                paths = render_report_charts(summary, Path(tmpdir), self.tz, tariff_down_mbps=300.0)
                self.assertEqual(len(paths), 3)
                for p in paths:
                    self.assertTrue(p.is_file())
                    self.assertGreater(p.stat().st_size, 15_000)
        finally:
            storage.close()

    def test_render_sparse_single_probe_charts(self) -> None:
        storage = Storage(":memory:")
        try:
            now_ts = 1_796_331_600
            storage.insert_ping_sample(
                PingSampleRecord(
                    ts=now_ts - 30,
                    status="up",
                    gateway_ip="192.168.1.1",
                    gateway_up=True,
                    gateway_rtt_ms=2.5,
                    gateway_loss_pct=0.0,
                    ext_up=True,
                    ext_rtt_min_ms=9.0,
                    ext_rtt_avg_ms=11.0,
                    ext_rtt_max_ms=14.0,
                    ext_jitter_ms=1.2,
                    ext_loss_pct=0.0,
                    dns_ok=True,
                    dns_ms=10.5,
                    targets={},
                )
            )
            summary = build_report_summary(storage, now_ts, self.tz)
            with tempfile.TemporaryDirectory() as tmpdir:
                paths = render_report_charts(summary, Path(tmpdir), self.tz)
                self.assertEqual(len(paths), 3)
                for p in paths:
                    self.assertTrue(p.is_file())
                    self.assertGreater(p.stat().st_size, 10_000)
        finally:
            storage.close()


if __name__ == "__main__":
    unittest.main()
