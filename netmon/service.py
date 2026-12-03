"""Background daemon service, report scheduler, and Telegram command handler."""

from __future__ import annotations

import asyncio
import logging
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

from netmon.analytics import build_report_summary
from netmon.charts import render_report_charts
from netmon.config import Config
from netmon.probes import (
    detect_active_interface,
    detect_gateway_ip,
    fetch_cloudflare_trace,
    run_cloudflare_speedtest,
    run_network_probe,
)
from netmon.report import format_daily_caption, format_outage_recovery_message, format_status_message
from netmon.storage import Storage
from netmon.telegram import TelegramClient, TelegramError

log = logging.getLogger("netmon")


class MonitorService:
    """Coordinates network probes, analytics reporting, and Telegram bot commands."""

    def __init__(self, config: Config, storage: Storage, telegram: TelegramClient | None = None) -> None:
        self.config = config
        self.storage = storage
        self.telegram = telegram
        self.gateway_ip = config.gateway_ip
        self._speedtest_lock = asyncio.Lock()
        self._report_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()

    async def init(self) -> None:
        self.gateway_ip = await detect_gateway_ip(self.config.gateway_ip)
        log.info("Initialized MonitorService (gateway=%s, tz=%s)", self.gateway_ip, self.config.timezone_name)

    def request_stop(self) -> None:
        self._stop_event.set()

    async def _sleep_or_stop(self, seconds: float) -> bool:
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=max(0.1, seconds))
            return True
        except asyncio.TimeoutError:
            return False

    async def run_once(self) -> dict[str, object]:
        """Run one ping+DNS probe, one IP check, and one speedtest (used by --probe-once)."""
        await self.init()
        sample = await run_network_probe(
            gateway_ip=self.gateway_ip,
            targets=self.config.ping_targets,
            dns_domains=self.config.dns_domains,
        )
        self.storage.insert_ping_sample(sample)
        self.storage.update_outage_state(sample.ts, sample.status)

        speed = await run_cloudflare_speedtest()
        self.storage.insert_speed_test(speed)
        if speed.public_ip:
            self.storage.record_public_ip(speed.ts, speed.public_ip, speed.colo)
        else:
            ip, colo = await fetch_cloudflare_trace()
            if ip:
                self.storage.record_public_ip(int(time.time()), ip, colo)

        return {
            "status": sample.status,
            "gateway_ip": sample.gateway_ip,
            "gateway_rtt_ms": sample.gateway_rtt_ms,
            "ext_rtt_avg_ms": sample.ext_rtt_avg_ms,
            "ext_loss_pct": sample.ext_loss_pct,
            "dns_ok": sample.dns_ok,
            "dns_ms": sample.dns_ms,
            "speed_ok": speed.ok,
            "download_mbps": speed.download_mbps,
            "upload_mbps": speed.upload_mbps,
            "colo": speed.colo,
            "public_ip": speed.public_ip,
            "speed_error": speed.error,
        }

    async def send_daily_report(self, end_ts: int | None = None, mark_date: str | None = None) -> None:
        """Render 3 charts and send the 24h report album to Telegram."""
        if not self.telegram:
            raise RuntimeError("Telegram client is not configured")

        async with self._report_lock:
            now_ts = int(end_ts if end_ts is not None else time.time())
            summary = build_report_summary(self.storage, now_ts, self.config.tz)
            caption_html, overflow_html = format_daily_caption(summary, self.config.tz)

            with tempfile.TemporaryDirectory(prefix="netmon_charts_") as tmpdir:
                chart_paths = await asyncio.to_thread(
                    render_report_charts,
                    summary,
                    Path(tmpdir),
                    self.config.tz,
                    self.config.tariff_down_mbps,
                    self.config.tariff_up_mbps,
                )
                await self.telegram.send_media_group(
                    self.config.telegram_chat_id,
                    chart_paths,
                    caption_html,
                )
                if overflow_html:
                    await self.telegram.send_message(self.config.telegram_chat_id, overflow_html)

            if mark_date:
                self.storage.mark_report_sent(mark_date, now_ts)
            log.info("Daily report sent (probes=%d, speeds=%d)", summary.probe_count, summary.speed_count)

    async def _send_recovery_alert_if_needed(self, start_ts: int, end_ts: int, cause: str, outage_id: int) -> None:
        if not self.telegram or self.config.outage_alert_min_minutes <= 0:
            return
        duration = end_ts - start_ts
        if duration < self.config.outage_alert_min_minutes * 60:
            return
        msg = format_outage_recovery_message(cause, start_ts, end_ts, self.config.tz)
        try:
            await self.telegram.send_message(self.config.telegram_chat_id, msg)
            self.storage.mark_outage_notified(outage_id)
            log.info("Sent outage recovery alert (id=%d, duration=%ds)", outage_id, duration)
        except TelegramError as exc:
            log.warning("Failed to send outage recovery alert: %s", exc)

    async def _ping_loop(self) -> None:
        while not self._stop_event.is_set():
            loop_start = time.monotonic()
            try:
                sample = await run_network_probe(
                    gateway_ip=self.gateway_ip,
                    targets=self.config.ping_targets,
                    dns_domains=self.config.dns_domains,
                )
                self.storage.insert_ping_sample(sample)
                closed = self.storage.update_outage_state(sample.ts, sample.status)
                if closed is not None and not closed.notified and closed.end_ts is not None:
                    await self._send_recovery_alert_if_needed(
                        closed.start_ts,
                        closed.end_ts,
                        closed.cause,
                        closed.id,
                    )
            except Exception as exc:
                log.exception("Ping probe cycle failed: %s", exc)

            elapsed = time.monotonic() - loop_start
            wait_sec = max(1.0, self.config.ping_interval_sec - elapsed)
            if await self._sleep_or_stop(wait_sec):
                break

    async def _ip_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                ip, colo = await fetch_cloudflare_trace()
                if ip:
                    changed = self.storage.record_public_ip(int(time.time()), ip, colo)
                    if changed:
                        log.info("Public IP changed to %s (colo=%s)", ip, colo)
            except Exception as exc:
                log.warning("IP check failed: %s", exc)
            if await self._sleep_or_stop(self.config.ip_check_interval_sec):
                break

    async def _run_and_store_speedtest(self) -> tuple[bool, object]:
        async with self._speedtest_lock:
            rec = await run_cloudflare_speedtest()
            self.storage.insert_speed_test(rec)
            if rec.public_ip:
                self.storage.record_public_ip(rec.ts, rec.public_ip, rec.colo)
            if rec.ok:
                log.info(
                    "Speedtest OK: down=%.1f Mbps, up=%.1f Mbps, lat=%.1f ms, colo=%s",
                    rec.download_mbps or 0.0,
                    rec.upload_mbps or 0.0,
                    rec.latency_ms or 0.0,
                    rec.colo,
                )
            else:
                log.warning("Speedtest failed: %s", rec.error)
            return rec.ok, rec

    async def _speedtest_loop(self) -> None:
        latest = self.storage.get_latest_speed_test(ok_only=True)
        now = int(time.time())
        if latest and (now - int(latest["ts"])) < (self.config.speedtest_interval_sec - 300):
            initial_wait = max(10, self.config.speedtest_interval_sec - (now - int(latest["ts"])))
            if await self._sleep_or_stop(initial_wait):
                return

        while not self._stop_event.is_set():
            try:
                await self._run_and_store_speedtest()
            except Exception as exc:
                log.exception("Speedtest cycle crashed: %s", exc)
            if await self._sleep_or_stop(self.config.speedtest_interval_sec):
                break

    async def _report_scheduler_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                now_dt = datetime.now(self.config.tz)
                today_str = now_dt.date().isoformat()
                scheduled_dt = now_dt.replace(
                    hour=self.config.report_hour,
                    minute=self.config.report_minute,
                    second=0,
                    microsecond=0,
                )
                if now_dt >= scheduled_dt and not self.storage.is_report_sent(today_str):
                    try:
                        await self.send_daily_report(end_ts=int(now_dt.timestamp()), mark_date=today_str)
                    except TelegramError as exc:
                        log.warning("Daily report delivery failed (will retry in 2m): %s", exc)
                        if await self._sleep_or_stop(120):
                            break
                        continue
            except Exception as exc:
                log.exception("Report scheduler error: %s", exc)

            if await self._sleep_or_stop(30):
                break

    async def _retention_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                deleted = self.storage.prune_old_data(int(time.time()), self.config.retention_days)
                if deleted > 0:
                    log.info("Pruned %d expired database rows", deleted)
            except Exception as exc:
                log.warning("Retention prune failed: %s", exc)
            if await self._sleep_or_stop(86400):
                break

    async def _handle_bot_command(self, text: str) -> None:
        if not self.telegram:
            return
        cmd = text.strip().split()[0].split("@")[0].lower()
        chat_id = self.config.telegram_chat_id

        if cmd in ("/start", "/help"):
            help_text = (
                "📡 <b>Home Network Monitor</b>\n\n"
                "Команды:\n"
                "• /status — текущее состояние сети и последний speedtest\n"
                "• /report — отчёт с графиками за последние 24 часа\n"
                "• /speedtest — внеочередной замер скорости Cloudflare\n"
                "• /help — эта справка\n\n"
                f"Ежедневный отчёт приходит в {self.config.report_hour:02d}:{self.config.report_minute:02d} "
                f"({self.config.timezone_name})."
            )
            await self.telegram.send_message(chat_id, help_text)
        elif cmd == "/status":
            now_ts = int(time.time())
            summary = build_report_summary(self.storage, now_ts, self.config.tz)
            latest_ping = self.storage.get_latest_ping_sample()
            latest_speed = self.storage.get_latest_speed_test(ok_only=True)
            active_iface = await detect_active_interface()
            msg = format_status_message(
                summary,
                dict(latest_ping) if latest_ping else None,
                dict(latest_speed) if latest_speed else None,
                self.config.tz,
                active_iface=active_iface,
            )
            await self.telegram.send_message(chat_id, msg)
        elif cmd == "/report":
            await self.telegram.send_message(chat_id, "⏳ Формирую графики за последние 24 часа...")
            await self.send_daily_report()
        elif cmd == "/speedtest":
            if self._speedtest_lock.locked():
                await self.telegram.send_message(chat_id, "⏳ Замер скорости уже выполняется, подождите ~15 сек.")
                return
            await self.telegram.send_message(chat_id, "🚀 Запускаю замер скорости через Cloudflare...")
            ok, rec = await self._run_and_store_speedtest()
            if ok:
                msg = (
                    "✅ <b>Замер скорости завершён</b>\n"
                    f"↓ Download: <b>{rec.download_mbps:.1f}</b> Мбит/с\n"
                    f"↑ Upload: <b>{rec.upload_mbps:.1f}</b> Мбит/с\n"
                    f"⏱ Латентность HTTPS: {rec.latency_ms:.1f} мс\n"
                    f"🌐 PoP: {rec.colo or '—'} · IP: <code>{rec.public_ip or '—'}</code>"
                )
            else:
                msg = f"❌ Не удалось выполнить замер скорости: {rec.error or 'ошибка сети'}"
            await self.telegram.send_message(chat_id, msg)

    async def _bot_polling_loop(self) -> None:
        if not self.telegram:
            return
        try:
            await self.telegram.set_my_commands()
        except TelegramError as exc:
            log.warning("Failed to register bot commands: %s", exc)

        offset_raw = self.storage.get_state("tg_update_offset")
        offset = int(offset_raw) if offset_raw and offset_raw.isdigit() else None

        while not self._stop_event.is_set():
            try:
                updates = await self.telegram.get_updates(offset=offset, timeout=25)
                for upd in updates:
                    upd_id = int(upd["update_id"])
                    offset = upd_id + 1
                    self.storage.set_state("tg_update_offset", str(offset))

                    msg = upd.get("message") or {}
                    chat = msg.get("chat") or {}
                    chat_id = chat.get("id")
                    text = msg.get("text") or ""
                    if chat_id != self.config.telegram_chat_id:
                        log.warning("Ignored message from unauthorized chat_id=%s", chat_id)
                        continue
                    if text.startswith("/"):
                        try:
                            await self._handle_bot_command(text)
                        except TelegramError as exc:
                            log.warning("Failed sending command response: %s", exc)
                        except Exception as exc:
                            log.exception("Command handler error: %s", exc)
            except TelegramError as exc:
                log.warning("Bot polling error (retry in 10s): %s", exc)
                if await self._sleep_or_stop(10):
                    break
            except Exception as exc:
                log.exception("Unexpected bot polling error: %s", exc)
                if await self._sleep_or_stop(10):
                    break

    async def run_forever(self) -> None:
        await self.init()
        tasks = [
            asyncio.create_task(self._ping_loop(), name="ping_loop"),
            asyncio.create_task(self._ip_loop(), name="ip_loop"),
            asyncio.create_task(self._speedtest_loop(), name="speedtest_loop"),
            asyncio.create_task(self._report_scheduler_loop(), name="report_scheduler_loop"),
            asyncio.create_task(self._retention_loop(), name="retention_loop"),
            asyncio.create_task(self._bot_polling_loop(), name="bot_polling_loop"),
        ]
        try:
            await self._stop_event.wait()
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


def generate_sample_database(storage: Storage, now_ts: int) -> None:
    """Populate a temporary/sample database with realistic 7-day data for --render-sample."""
    import math
    import random
    from netmon.storage import PingSampleRecord, SpeedTestRecord

    rng = random.Random(42)
    start_ts = now_ts - 7 * 86400
    # Add two synthetic outages in the last 24h
    outage1_start = now_ts - 14 * 3600
    outage1_end = outage1_start + 7 * 60
    outage2_start = now_ts - 5 * 3600
    outage2_end = outage2_start + 3 * 60

    t = start_ts
    while t <= now_ts:
        if outage1_start <= t <= outage1_end:
            st = "isp_down"
            gw_up, ext_up = True, False
            gw_rtt, ext_avg, ext_min, ext_max, jitter, loss = 2.4, None, None, None, None, 100.0
            dns_ok, dns_ms = False, None
        elif outage2_start <= t <= outage2_end:
            st = "local_down"
            gw_up, ext_up = False, False
            gw_rtt, ext_avg, ext_min, ext_max, jitter, loss = None, None, None, None, None, 100.0
            dns_ok, dns_ms = False, None
        else:
            st = "up"
            gw_up, ext_up = True, True
            wave = 3.0 * math.sin(t / 7200.0)
            ext_avg = round(max(6.0, 14.0 + wave + rng.gauss(0, 1.8)), 2)
            ext_min = round(max(4.0, ext_avg - rng.uniform(1.5, 3.0)), 2)
            ext_max = round(ext_avg + rng.uniform(2.0, 8.0), 2)
            jitter = round(rng.uniform(0.6, 3.2), 2)
            gw_rtt = round(rng.uniform(1.5, 4.2), 2)
            loss = 25.0 if rng.random() < 0.015 else 0.0
            dns_ok = rng.random() > 0.005
            dns_ms = round(rng.uniform(8.0, 22.0), 2) if dns_ok else None

        storage.insert_ping_sample(
            PingSampleRecord(
                ts=t,
                status=st,
                gateway_ip="192.168.1.1",
                gateway_up=gw_up,
                gateway_rtt_ms=gw_rtt,
                gateway_loss_pct=0.0 if gw_up else 100.0,
                ext_up=ext_up,
                ext_rtt_min_ms=ext_min,
                ext_rtt_avg_ms=ext_avg,
                ext_rtt_max_ms=ext_max,
                ext_jitter_ms=jitter,
                ext_loss_pct=loss,
                dns_ok=dns_ok,
                dns_ms=dns_ms,
                targets={},
            )
        )
        t += 60 if t >= now_ts - 86400 else 600

    storage._conn.execute(
        "INSERT INTO outages (start_ts, end_ts, cause, notified) VALUES (?, ?, 'isp', 1)",
        (outage1_start, outage1_end),
    )
    storage._conn.execute(
        "INSERT INTO outages (start_ts, end_ts, cause, notified) VALUES (?, ?, 'local', 0)",
        (outage2_start, outage2_end),
    )

    st_t = start_ts
    while st_t <= now_ts:
        hour_factor = 1.0 - 0.15 * math.sin((st_t % 86400) / 86400.0 * math.pi)
        down = round(290.0 * hour_factor + rng.gauss(0, 18.0), 1)
        up = round(48.0 * hour_factor + rng.gauss(0, 4.0), 1)
        storage.insert_speed_test(
            SpeedTestRecord(
                ts=st_t,
                ok=True,
                download_mbps=max(20.0, down),
                upload_mbps=max(5.0, up),
                latency_ms=round(rng.uniform(11.0, 19.0), 1),
                colo="WAW",
                public_ip="203.0.113.42",
            )
        )
        st_t += 3600
    storage.record_public_ip(now_ts - 3600, "203.0.113.42", "WAW")
