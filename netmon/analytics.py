"""Analytics and deterministic verdict generation for 24h and 7-day windows."""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from netmon.storage import Storage


def _percentile(sorted_vals: list[float], pct: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    idx = (len(sorted_vals) - 1) * (pct / 100.0)
    lo = int(idx)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = idx - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


@dataclass(frozen=True, slots=True)
class OutageWindowItem:
    start_ts: int
    end_ts: int
    duration_sec: int
    cause: str  # 'isp' | 'local'
    ongoing: bool


@dataclass(frozen=True, slots=True)
class DailyTrendBucket:
    date_label: str  # e.g. '03.12'
    iso_date: str
    uptime_pct: float | None
    probe_count: int
    avg_down_mbps: float | None
    avg_up_mbps: float | None


@dataclass(frozen=True, slots=True)
class ReportSeries:
    ping_ts: list[int]
    status: list[str]
    ext_rtt_min: list[float | None]
    ext_rtt_avg: list[float | None]
    ext_rtt_max: list[float | None]
    ext_jitter: list[float | None]
    ext_loss_pct: list[float]
    gw_rtt: list[float | None]
    dns_ok: list[bool]
    dns_ms: list[float | None]
    speed_ts: list[int]
    speed_down: list[float]
    speed_up: list[float]
    speed_latency: list[float | None]
    daily_trend: list[DailyTrendBucket]


@dataclass(frozen=True, slots=True)
class ReportSummary:
    start_ts: int
    end_ts: int
    probe_count: int
    internet_uptime_pct: float | None
    local_uptime_pct: float | None
    outages: list[OutageWindowItem]
    total_outage_sec: int
    ping_avg_ms: float | None
    ping_p50_ms: float | None
    ping_p95_ms: float | None
    ping_max_ms: float | None
    gw_ping_avg_ms: float | None
    jitter_avg_ms: float | None
    loss_avg_pct: float | None
    loss_probes_count: int
    dns_avg_ms: float | None
    dns_p95_ms: float | None
    dns_fail_count: int
    speed_count: int
    down_avg_mbps: float | None
    down_min_mbps: float | None
    down_max_mbps: float | None
    best_down_ts: int | None
    worst_down_ts: int | None
    up_avg_mbps: float | None
    up_min_mbps: float | None
    up_max_mbps: float | None
    week_down_avg_mbps: float | None
    week_up_avg_mbps: float | None
    down_delta_pct: float | None
    up_delta_pct: float | None
    current_ip: str | None
    current_colo: str | None
    ip_changes_24h: int
    score: int
    verdict_emoji: str
    verdict_label: str
    highlights: list[str]
    series: ReportSeries


def _compute_verdict(
    probe_count: int,
    internet_uptime_pct: float | None,
    loss_avg_pct: float | None,
    ping_p95_ms: float | None,
    down_delta_pct: float | None,
    dns_fail_count: int,
    outages: list[OutageWindowItem],
) -> tuple[int, str, str, list[str]]:
    if probe_count == 0 or internet_uptime_pct is None:
        return 0, "⚪", "Недостаточно данных", ["Пока мало замеров за последние 24 часа."]

    score = 100.0
    score -= max(0.0, 100.0 - internet_uptime_pct) * 8.0
    if loss_avg_pct is not None:
        score -= min(25.0, loss_avg_pct * 4.0)
    if ping_p95_ms is not None and ping_p95_ms > 50.0:
        score -= min(15.0, (ping_p95_ms - 50.0) * 0.2)
    if dns_fail_count > 0:
        score -= min(10.0, dns_fail_count * 1.5)
    if down_delta_pct is not None and down_delta_pct < -20.0:
        score -= min(10.0, (-down_delta_pct - 20.0) * 0.3)

    final_score = max(0, min(100, round(score)))
    if final_score >= 92 and internet_uptime_pct >= 99.5:
        emoji, label = "🟢", "Отлично"
    elif final_score >= 78 and internet_uptime_pct >= 98.0:
        emoji, label = "🟡", "Хорошо, с нюансами"
    elif final_score >= 55:
        emoji, label = "🟠", "Были проблемы"
    else:
        emoji, label = "🔴", "Плохое качество"

    highlights: list[str] = []
    if not outages:
        highlights.append("Без обрывов связи за сутки")
    else:
        isp_count = sum(1 for o in outages if o.cause == "isp")
        local_count = sum(1 for o in outages if o.cause == "local")
        parts = []
        if isp_count:
            parts.append(f"провайдер: {isp_count}")
        if local_count:
            parts.append(f"Wi-Fi/роутер: {local_count}")
        highlights.append(f"Зафиксировано обрывов: {len(outages)} ({', '.join(parts)})")

    if down_delta_pct is not None and abs(down_delta_pct) >= 10.0:
        sign = "+" if down_delta_pct > 0 else ""
        highlights.append(f"Скорость Download {sign}{down_delta_pct:.0f}% к среднему за 7 дней")

    if loss_avg_pct is not None and loss_avg_pct >= 1.0:
        highlights.append(f"Повышенная потеря пакетов: {loss_avg_pct:.1f}%")
    elif ping_p95_ms is not None and ping_p95_ms >= 60.0:
        highlights.append(f"Высокий p95 пинг: {ping_p95_ms:.0f} мс")

    if dns_fail_count > 0:
        highlights.append(f"Ошибок DNS: {dns_fail_count}")

    return final_score, emoji, label, highlights[:3]


def build_report_summary(storage: Storage, end_ts: int, tz: ZoneInfo) -> ReportSummary:
    """Aggregate 24h metrics and 7-day comparison buckets from SQLite."""
    end_ts = int(end_ts)
    start_ts = end_ts - 86400

    ping_rows = storage.get_ping_samples(start_ts, end_ts)
    speed_rows = storage.get_speed_tests(start_ts, end_ts)
    outage_rows = storage.get_outages_overlapping(start_ts, end_ts)
    ip_events = storage.get_ip_events(start_ts, end_ts)

    probe_count = len(ping_rows)
    ext_up_count = sum(1 for r in ping_rows if int(r["ext_up"]) == 1)
    gw_up_count = sum(1 for r in ping_rows if int(r["gateway_up"]) == 1)

    internet_uptime_pct = round(100.0 * ext_up_count / probe_count, 2) if probe_count else None
    local_uptime_pct = round(100.0 * gw_up_count / probe_count, 2) if probe_count else None

    outages: list[OutageWindowItem] = []
    total_outage_sec = 0
    for o in outage_rows:
        clipped_start = max(start_ts, o.start_ts)
        clipped_end = min(end_ts, o.end_ts if o.end_ts is not None else end_ts)
        dur = max(0, clipped_end - clipped_start)
        total_outage_sec += dur
        outages.append(
            OutageWindowItem(
                start_ts=clipped_start,
                end_ts=clipped_end,
                duration_sec=dur,
                cause=o.cause,
                ongoing=o.end_ts is None,
            )
        )

    ext_avgs = sorted(float(r["ext_rtt_avg_ms"]) for r in ping_rows if r["ext_rtt_avg_ms"] is not None)
    gw_avgs = [float(r["gateway_rtt_ms"]) for r in ping_rows if r["gateway_rtt_ms"] is not None]
    jitters = [float(r["ext_jitter_ms"]) for r in ping_rows if r["ext_jitter_ms"] is not None]
    losses = [float(r["ext_loss_pct"]) for r in ping_rows]
    dns_vals = sorted(float(r["dns_ms"]) for r in ping_rows if int(r["dns_ok"]) == 1 and r["dns_ms"] is not None)
    dns_fail_count = sum(1 for r in ping_rows if int(r["dns_ok"]) == 0)

    ping_avg = round(statistics.fmean(ext_avgs), 1) if ext_avgs else None
    ping_p50 = round(_percentile(ext_avgs, 50), 1) if ext_avgs else None
    ping_p95 = round(_percentile(ext_avgs, 95), 1) if ext_avgs else None
    ping_max = round(max(float(r["ext_rtt_max_ms"]) for r in ping_rows if r["ext_rtt_max_ms"] is not None), 1) if ext_avgs else None
    gw_ping_avg = round(statistics.fmean(gw_avgs), 1) if gw_avgs else None
    jitter_avg = round(statistics.fmean(jitters), 1) if jitters else None
    loss_avg = round(statistics.fmean(losses), 2) if losses else None
    loss_probes_count = sum(1 for r in ping_rows if float(r["ext_loss_pct"]) > 0.0)

    dns_avg = round(statistics.fmean(dns_vals), 1) if dns_vals else None
    dns_p95 = round(_percentile(dns_vals, 95), 1) if dns_vals else None

    ok_speeds = [r for r in speed_rows if int(r["ok"]) == 1 and r["download_mbps"] is not None and r["upload_mbps"] is not None]
    down_vals = [float(r["download_mbps"]) for r in ok_speeds]
    up_vals = [float(r["upload_mbps"]) for r in ok_speeds]

    best_row = max(ok_speeds, key=lambda r: float(r["download_mbps"])) if ok_speeds else None
    worst_row = min(ok_speeds, key=lambda r: float(r["download_mbps"])) if ok_speeds else None

    # 7-day daily buckets in local timezone ending on end_ts's local date
    end_dt = datetime.fromtimestamp(end_ts, tz=tz)
    end_date = end_dt.date()
    week_start_dt = datetime(end_date.year, end_date.month, end_date.day, tzinfo=tz) - timedelta(days=6)
    week_start_ts = int(week_start_dt.timestamp())

    week_pings = storage.get_ping_samples(week_start_ts, end_ts)
    week_speeds = storage.get_speed_tests(week_start_ts, end_ts)

    pings_by_day: dict[str, list[int]] = {}
    for r in week_pings:
        day_iso = datetime.fromtimestamp(int(r["ts"]), tz=tz).date().isoformat()
        pings_by_day.setdefault(day_iso, []).append(int(r["ext_up"]))

    speeds_by_day: dict[str, list[tuple[float, float]]] = {}
    week_down_all: list[float] = []
    week_up_all: list[float] = []
    for r in week_speeds:
        if int(r["ok"]) == 1 and r["download_mbps"] is not None and r["upload_mbps"] is not None:
            day_iso = datetime.fromtimestamp(int(r["ts"]), tz=tz).date().isoformat()
            d = float(r["download_mbps"])
            u = float(r["upload_mbps"])
            speeds_by_day.setdefault(day_iso, []).append((d, u))
            week_down_all.append(d)
            week_up_all.append(u)

    daily_trend: list[DailyTrendBucket] = []
    for offset in range(7):
        day_obj = (week_start_dt + timedelta(days=offset)).date()
        iso = day_obj.isoformat()
        day_pings = pings_by_day.get(iso, [])
        day_speeds = speeds_by_day.get(iso, [])
        daily_trend.append(
            DailyTrendBucket(
                date_label=day_obj.strftime("%d.%m"),
                iso_date=iso,
                uptime_pct=round(100.0 * sum(day_pings) / len(day_pings), 2) if day_pings else None,
                probe_count=len(day_pings),
                avg_down_mbps=round(statistics.fmean(x[0] for x in day_speeds), 1) if day_speeds else None,
                avg_up_mbps=round(statistics.fmean(x[1] for x in day_speeds), 1) if day_speeds else None,
            )
        )

    down_avg = round(statistics.fmean(down_vals), 1) if down_vals else None
    up_avg = round(statistics.fmean(up_vals), 1) if up_vals else None
    week_down_avg = round(statistics.fmean(week_down_all), 1) if week_down_all else None
    week_up_avg = round(statistics.fmean(week_up_all), 1) if week_up_all else None

    down_delta_pct = (
        round((down_avg - week_down_avg) * 100.0 / week_down_avg, 1)
        if down_avg is not None and week_down_avg and len(week_down_all) > len(down_vals)
        else None
    )
    up_delta_pct = (
        round((up_avg - week_up_avg) * 100.0 / week_up_avg, 1)
        if up_avg is not None and week_up_avg and len(week_up_all) > len(up_vals)
        else None
    )

    latest_speed = storage.get_latest_speed_test(ok_only=True)
    current_ip = storage.get_state("last_public_ip") or (
        str(latest_speed["public_ip"]) if latest_speed and latest_speed["public_ip"] else None
    )
    current_colo = storage.get_state("last_colo") or (
        str(latest_speed["colo"]) if latest_speed and latest_speed["colo"] else None
    )

    score, v_emoji, v_label, highlights = _compute_verdict(
        probe_count=probe_count,
        internet_uptime_pct=internet_uptime_pct,
        loss_avg_pct=loss_avg,
        ping_p95_ms=ping_p95,
        down_delta_pct=down_delta_pct,
        dns_fail_count=dns_fail_count,
        outages=outages,
    )

    series = ReportSeries(
        ping_ts=[int(r["ts"]) for r in ping_rows],
        status=[str(r["status"]) for r in ping_rows],
        ext_rtt_min=[float(r["ext_rtt_min_ms"]) if r["ext_rtt_min_ms"] is not None else None for r in ping_rows],
        ext_rtt_avg=[float(r["ext_rtt_avg_ms"]) if r["ext_rtt_avg_ms"] is not None else None for r in ping_rows],
        ext_rtt_max=[float(r["ext_rtt_max_ms"]) if r["ext_rtt_max_ms"] is not None else None for r in ping_rows],
        ext_jitter=[float(r["ext_jitter_ms"]) if r["ext_jitter_ms"] is not None else None for r in ping_rows],
        ext_loss_pct=[float(r["ext_loss_pct"]) for r in ping_rows],
        gw_rtt=[float(r["gateway_rtt_ms"]) if r["gateway_rtt_ms"] is not None else None for r in ping_rows],
        dns_ok=[int(r["dns_ok"]) == 1 for r in ping_rows],
        dns_ms=[float(r["dns_ms"]) if r["dns_ms"] is not None else None for r in ping_rows],
        speed_ts=[int(r["ts"]) for r in ok_speeds],
        speed_down=down_vals,
        speed_up=up_vals,
        speed_latency=[float(r["latency_ms"]) if r["latency_ms"] is not None else None for r in ok_speeds],
        daily_trend=daily_trend,
    )

    return ReportSummary(
        start_ts=start_ts,
        end_ts=end_ts,
        probe_count=probe_count,
        internet_uptime_pct=internet_uptime_pct,
        local_uptime_pct=local_uptime_pct,
        outages=outages,
        total_outage_sec=total_outage_sec,
        ping_avg_ms=ping_avg,
        ping_p50_ms=ping_p50,
        ping_p95_ms=ping_p95,
        ping_max_ms=ping_max,
        gw_ping_avg_ms=gw_ping_avg,
        jitter_avg_ms=jitter_avg,
        loss_avg_pct=loss_avg,
        loss_probes_count=loss_probes_count,
        dns_avg_ms=dns_avg,
        dns_p95_ms=dns_p95,
        dns_fail_count=dns_fail_count,
        speed_count=len(ok_speeds),
        down_avg_mbps=down_avg,
        down_min_mbps=round(min(down_vals), 1) if down_vals else None,
        down_max_mbps=round(max(down_vals), 1) if down_vals else None,
        best_down_ts=int(best_row["ts"]) if best_row else None,
        worst_down_ts=int(worst_row["ts"]) if worst_row else None,
        up_avg_mbps=up_avg,
        up_min_mbps=round(min(up_vals), 1) if up_vals else None,
        up_max_mbps=round(max(up_vals), 1) if up_vals else None,
        week_down_avg_mbps=week_down_avg,
        week_up_avg_mbps=week_up_avg,
        down_delta_pct=down_delta_pct,
        up_delta_pct=up_delta_pct,
        current_ip=current_ip,
        current_colo=current_colo,
        ip_changes_24h=len(ip_events),
        score=score,
        verdict_emoji=v_emoji,
        verdict_label=v_label,
        highlights=highlights,
        series=series,
    )
