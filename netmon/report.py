"""Deterministic Telegram HTML report and alert formatters."""

from __future__ import annotations

import html
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from netmon.analytics import OutageWindowItem, ReportSummary

_TAG_STRIP_RE = re.compile(r"<[^>]+>")


def format_duration(seconds: int) -> str:
    """Format duration in seconds into concise Russian text."""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} сек"
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours > 0:
        return f"{hours} ч {minutes} мин" if minutes else f"{hours} ч"
    return f"{minutes} мин" if sec < 30 else f"{minutes} мин {sec} сек"


def visible_len(html_text: str) -> int:
    """Approximate Telegram caption length after HTML entity/tag parsing."""
    plain = _TAG_STRIP_RE.sub("", html_text)
    return len(html.unescape(plain))


def _cause_label(cause: str) -> str:
    return "Wi-Fi / роутер" if cause == "local" else "провайдер"


def _format_outage_line(o: OutageWindowItem, tz: ZoneInfo) -> str:
    t1 = datetime.fromtimestamp(o.start_ts, tz=tz).strftime("%H:%M")
    t2 = "сейчас" if o.ongoing else datetime.fromtimestamp(o.end_ts, tz=tz).strftime("%H:%M")
    dur = format_duration(o.duration_sec)
    return f"• {t1}–{t2} ({dur}) — {_cause_label(o.cause)}"


def format_daily_caption(summary: ReportSummary, tz: ZoneInfo) -> tuple[str, str | None]:
    """Build Telegram HTML album caption (<= 1024 visible chars) + optional overflow message."""
    dt_start = datetime.fromtimestamp(summary.start_ts, tz=tz)
    dt_end = datetime.fromtimestamp(summary.end_ts, tz=tz)
    date_header = dt_end.strftime("%d.%m.%Y")
    window_str = f"{dt_start.strftime('%d.%m %H:%M')} → {dt_end.strftime('%H:%M')}"

    uptime_str = f"{summary.internet_uptime_pct:.2f}%" if summary.internet_uptime_pct is not None else "—"
    gw_up_str = f"{summary.local_uptime_pct:.2f}%" if summary.local_uptime_pct is not None else "—"

    if summary.outages:
        downtime_info = f"{len(summary.outages)} ({format_duration(summary.total_outage_sec)})"
    else:
        downtime_info = "0"

    ping_str = (
        f"ср. {summary.ping_avg_ms:.1f} / p95 {summary.ping_p95_ms:.1f} / макс {summary.ping_max_ms:.1f} мс"
        if summary.ping_avg_ms is not None and summary.ping_p95_ms is not None and summary.ping_max_ms is not None
        else "—"
    )
    jitter_str = f"{summary.jitter_avg_ms:.1f} мс" if summary.jitter_avg_ms is not None else "—"
    loss_str = f"{summary.loss_avg_pct:.2f}%" if summary.loss_avg_pct is not None else "—"
    dns_str = (
        f"ср. {summary.dns_avg_ms:.1f} / p95 {summary.dns_p95_ms:.1f} мс (ошибок: {summary.dns_fail_count})"
        if summary.dns_avg_ms is not None and summary.dns_p95_ms is not None
        else f"ошибок: {summary.dns_fail_count}"
    )

    if summary.down_avg_mbps is not None and summary.up_avg_mbps is not None:
        delta_txt = ""
        if summary.down_delta_pct is not None:
            sign = "+" if summary.down_delta_pct > 0 else ""
            delta_txt = f" ({sign}{summary.down_delta_pct:.0f}% к 7д)"
        speed_line = (
            f"↓ <b>{summary.down_avg_mbps:.1f}</b> (мин {summary.down_min_mbps:.1f} / макс {summary.down_max_mbps:.1f}) Мбит/с{delta_txt}\n"
            f"↑ <b>{summary.up_avg_mbps:.1f}</b> (мин {summary.up_min_mbps:.1f} / макс {summary.up_max_mbps:.1f}) Мбит/с"
        )
        if summary.best_down_ts and summary.worst_down_ts and summary.speed_count >= 2:
            best_h = datetime.fromtimestamp(summary.best_down_ts, tz=tz).strftime("%H:%M")
            worst_h = datetime.fromtimestamp(summary.worst_down_ts, tz=tz).strftime("%H:%M")
            speed_line += f"\nЛучший час: {best_h} · Худший: {worst_h}"
    else:
        speed_line = "Пока нет успешных замеров скорости"

    ip_parts: list[str] = []
    if summary.current_ip:
        ip_parts.append(f"<code>{html.escape(summary.current_ip)}</code>")
    if summary.current_colo:
        ip_parts.append(f"PoP: {html.escape(summary.current_colo)}")
    if summary.ip_changes_24h > 0:
        ip_parts.append(f"смен за 24ч: {summary.ip_changes_24h}")
    ip_line = " · ".join(ip_parts) if ip_parts else "—"

    def _tz_name(z) -> str:
        return getattr(z, "key", None) or z.tzname(None) or "UTC"

    lines = [
        f"📡 <b>Отчёт по интернету — {date_header}</b>",
        f"<i>Окно: {window_str} ({html.escape(_tz_name(tz))})</i>",
        "",
        f"{summary.verdict_emoji} <b>{html.escape(summary.verdict_label)}</b> ({summary.score}/100)",
    ]
    for h in summary.highlights:
        lines.append(f"• {html.escape(h)}")

    lines.extend(
        [
            "",
            f"<b>Uptime:</b> интернет <b>{uptime_str}</b> · роутер {gw_up_str} · обрывов: {downtime_info}",
            f"<b>Пинг:</b> {ping_str}",
            f"<b>Джиттер / Потери:</b> {jitter_str} / {loss_str}",
            f"<b>DNS:</b> {dns_str}",
            "",
            "<b>Скорость (Cloudflare):</b>",
            speed_line,
            f"<b>Внешний IP:</b> {ip_line}",
        ]
    )

    base_caption = "\n".join(lines)
    if not summary.outages:
        return base_caption, None

    outage_lines = [_format_outage_line(o, tz) for o in summary.outages]
    candidate = base_caption + "\n\n<b>Обрывы за сутки:</b>\n" + "\n".join(outage_lines)
    if visible_len(candidate) <= 980:
        return candidate, None

    # Fit as many outage lines as safely stay under Telegram's 1024-char caption limit
    fitted: list[str] = []
    overflow: list[str] = []
    header = "\n\n<b>Обрывы за сутки:</b>"
    for item in outage_lines:
        test_block = header + "\n" + "\n".join(fitted + [item]) + "\n<i>…продолжение ниже</i>"
        if visible_len(base_caption + test_block) <= 960:
            fitted.append(item)
        else:
            overflow.append(item)

    if fitted:
        caption = base_caption + header + "\n" + "\n".join(fitted)
        if overflow:
            caption += "\n<i>…полный список ниже</i>"
    else:
        caption = base_caption
        overflow = outage_lines

    overflow_msg = None
    if overflow:
        overflow_msg = "📋 <b>Полный список обрывов за 24ч:</b>\n" + "\n".join(outage_lines)
    return caption, overflow_msg


def format_status_message(
    summary: ReportSummary,
    latest_ping: dict | None,
    latest_speed: dict | None,
    tz: ZoneInfo,
    active_iface: str | None = None,
) -> str:
    """Format concise live status reply for /status."""
    if not latest_ping:
        return "ℹ️ Данных пока нет — мониторинг только запущен. Подождите ~1 минуту."

    st = str(latest_ping["status"])
    if st == "up":
        state_line = "🟢 <b>Интернет работает</b>"
    elif st == "isp_down":
        state_line = "🔴 <b>Нет интернета (проблема провайдера)</b>"
    else:
        state_line = "🟠 <b>Нет связи с роутером / Wi-Fi</b>"

    ts_str = datetime.fromtimestamp(int(latest_ping["ts"]), tz=tz).strftime("%H:%M:%S")
    ext_ping = f"{latest_ping['ext_rtt_avg_ms']:.1f} мс" if latest_ping["ext_rtt_avg_ms"] is not None else "—"
    gw_ping = f"{latest_ping['gateway_rtt_ms']:.1f} мс" if latest_ping["gateway_rtt_ms"] is not None else "—"
    dns_str = f"{latest_ping['dns_ms']:.1f} мс" if latest_ping["dns_ms"] is not None else "ошибка"
    loss_str = f"{latest_ping['ext_loss_pct']:.0f}%"

    if latest_speed:
        spd_dt = datetime.fromtimestamp(int(latest_speed["ts"]), tz=tz).strftime("%H:%M")
        spd_str = (
            f"↓ <b>{latest_speed['download_mbps']:.1f}</b> / "
            f"↑ <b>{latest_speed['upload_mbps']:.1f}</b> Мбит/с ({spd_dt})"
        )
    else:
        spd_str = "ещё не измерялась"

    uptime_24 = f"{summary.internet_uptime_pct:.2f}%" if summary.internet_uptime_pct is not None else "—"
    ip_str = html.escape(summary.current_ip) if summary.current_ip else "—"

    tz_label = getattr(tz, "key", None) or tz.tzname(None) or "UTC"
    body = [
        state_line,
        f"<i>Последний замер: {ts_str} ({html.escape(tz_label)})</i>",
        "",
    ]
    if active_iface:
        body.append(f"<b>Интерфейс:</b> {html.escape(active_iface)}")
    body.extend(
        [
            f"<b>Пинг (инет / роутер):</b> {ext_ping} / {gw_ping}",
            f"<b>Потери / DNS:</b> {loss_str} / {dns_str}",
            f"<b>Последний speedtest:</b> {spd_str}",
            f"<b>Uptime за 24ч:</b> {uptime_24} (замеров: {summary.probe_count})",
            f"<b>Внешний IP:</b> <code>{ip_str}</code>",
        ]
    )
    return "\n".join(body)


def format_outage_recovery_message(
    cause: str,
    start_ts: int,
    end_ts: int,
    tz: ZoneInfo,
) -> str:
    """Format recovery alert when an outage >= threshold ends."""
    t_start = datetime.fromtimestamp(start_ts, tz=tz).strftime("%H:%M:%S")
    t_end = datetime.fromtimestamp(end_ts, tz=tz).strftime("%H:%M:%S")
    dur = format_duration(end_ts - start_ts)
    return "\n".join(
        [
            "✅ <b>Связь восстановлена</b>",
            f"<b>Причина:</b> {_cause_label(cause)}",
            f"<b>Интервал:</b> {t_start} → {t_end}",
            f"<b>Длительность:</b> {dur}",
        ]
    )
