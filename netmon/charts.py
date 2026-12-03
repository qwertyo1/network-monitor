"""Dark-theme Matplotlib chart generator for Telegram media group reports."""

from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib.figure import Figure
from matplotlib.patches import Patch

from netmon.analytics import ReportSummary

BG_FIG = "#0F172A"
BG_AX = "#1E293B"
GRID_COL = "#334155"
TEXT_COL = "#E2E8F0"
MUTED_COL = "#94A3B8"
EMERALD = "#10B981"
SKY = "#38BDF8"
VIOLET = "#A78BFA"
AMBER = "#F59E0B"
ROSE = "#F43F5E"


def _apply_dark_style() -> None:
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "text.color": TEXT_COL,
            "axes.labelcolor": MUTED_COL,
            "xtick.color": MUTED_COL,
            "ytick.color": MUTED_COL,
            "axes.edgecolor": GRID_COL,
            "figure.facecolor": BG_FIG,
            "axes.facecolor": BG_AX,
        }
    )


def _style_axis(ax: plt.Axes) -> None:
    ax.set_facecolor(BG_AX)
    ax.grid(True, color=GRID_COL, linestyle="--", linewidth=0.6, alpha=0.6)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color(GRID_COL)
    ax.spines["bottom"].set_color(GRID_COL)
    ax.tick_params(labelsize=9)


def _format_time_axis(ax: plt.Axes, start_dt: datetime, end_dt: datetime, tz: ZoneInfo) -> None:
    ax.set_xlim(start_dt, end_dt)
    ax.xaxis.set_major_locator(mdates.HourLocator(interval=3, tz=tz))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=tz))


def _to_nan(values: list[float | None]) -> list[float]:
    return [float(v) if v is not None else math.nan for v in values]


def _render_uptime_ping_chart(
    summary: ReportSummary,
    out_path: Path,
    tz: ZoneInfo,
) -> Path:
    s = summary.series
    start_dt = datetime.fromtimestamp(summary.start_ts, tz=tz)
    end_dt = datetime.fromtimestamp(summary.end_ts, tz=tz)
    dts = [datetime.fromtimestamp(t, tz=tz) for t in s.ping_ts]

    fig = Figure(figsize=(11.0, 6.2), dpi=180, facecolor=BG_FIG)
    try:
        gs = fig.add_gridspec(2, 1, height_ratios=[1.0, 3.6], hspace=0.22, left=0.07, right=0.92, top=0.84, bottom=0.10)
        ax_up = fig.add_subplot(gs[0])
        ax_ping = fig.add_subplot(gs[1], sharex=ax_up)

        uptime_txt = f"{summary.internet_uptime_pct:.2f}%" if summary.internet_uptime_pct is not None else "n/a"
        ping_txt = f"{summary.ping_avg_ms:.1f} мс" if summary.ping_avg_ms is not None else "n/a"
        p95_txt = f"{summary.ping_p95_ms:.1f} мс" if summary.ping_p95_ms is not None else "n/a"
        loss_txt = f"{summary.loss_avg_pct:.2f}%" if summary.loss_avg_pct is not None else "n/a"

        fig.suptitle(
            "Uptime, Пинг и Потери пакетов (24ч)",
            x=0.07,
            y=0.95,
            ha="left",
            fontsize=15,
            fontweight="bold",
            color=TEXT_COL,
        )
        fig.text(
            0.07,
            0.895,
            f"Uptime: {uptime_txt}  •  Пинг средн.: {ping_txt}  •  p95: {p95_txt}  •  Потери: {loss_txt}",
            fontsize=10.5,
            color=MUTED_COL,
        )

        # Top timeline strip
        ax_up.set_facecolor(BG_AX)
        for spine in ax_up.spines.values():
            spine.set_color(GRID_COL)
        ax_up.set_ylim(0, 1)
        ax_up.set_yticks([])
        ax_up.set_ylabel("Статус", fontsize=9, color=MUTED_COL)

        if dts:
            color_map = {"up": EMERALD, "isp_down": ROSE, "local_down": AMBER}
            # Draw discrete 1-min segments around each probe
            half_width = 1.0 / 2880.0
            for idx, (dt_val, st) in enumerate(zip(dts, s.status)):
                num = mdates.date2num(dt_val)
                left = num - half_width
                right = num + half_width
                if idx + 1 < len(dts):
                    next_num = mdates.date2num(dts[idx + 1])
                    if next_num - num < 0.01:
                        right = next_num
                ax_up.axvspan(left, right, color=color_map.get(st, MUTED_COL), alpha=0.9, linewidth=0)
        else:
            ax_up.text(0.5, 0.5, "Нет данных за 24 часа", transform=ax_up.transAxes, ha="center", va="center", color=MUTED_COL)

        ax_up.legend(
            handles=[
                Patch(facecolor=EMERALD, label="OK"),
                Patch(facecolor=ROSE, label="Обрыв (провайдер)"),
                Patch(facecolor=AMBER, label="Обрыв (Wi-Fi/роутер)"),
            ],
            loc="upper right",
            ncol=3,
            frameon=False,
            fontsize=8.5,
            labelcolor=TEXT_COL,
        )
        plt.setp(ax_up.get_xticklabels(), visible=False)

        # Bottom ping & packet loss chart
        _style_axis(ax_ping)
        ax_ping.set_ylabel("Пинг (мс)", fontsize=10, color=TEXT_COL)

        if dts and any(v is not None for v in s.ext_rtt_avg):
            avg_vals = _to_nan(s.ext_rtt_avg)
            min_vals = _to_nan(s.ext_rtt_min)
            max_vals = _to_nan(s.ext_rtt_max)
            gw_vals = _to_nan(s.gw_rtt)

            ax_ping.fill_between(dts, min_vals, max_vals, color=SKY, alpha=0.18, label="Мин–Макс диапазон")
            ax_ping.plot(dts, avg_vals, color=SKY, linewidth=1.6, label="Интернет (ср.)")
            if any(v is not None for v in s.gw_rtt):
                ax_ping.plot(dts, gw_vals, color=EMERALD, linewidth=1.1, linestyle="--", alpha=0.85, label="Роутер (gateway)")

            valid_upper = [v for v in s.ext_rtt_max if v is not None] or [v for v in s.ext_rtt_avg if v is not None]
            if valid_upper:
                ax_ping.set_ylim(0, max(20.0, max(valid_upper) * 1.15))

            ax_loss = ax_ping.twinx()
            ax_loss.spines["top"].set_visible(False)
            ax_loss.spines["left"].set_visible(False)
            ax_loss.spines["bottom"].set_visible(False)
            ax_loss.spines["right"].set_color(GRID_COL)
            ax_loss.set_ylabel("Потери (%)", fontsize=9.5, color=ROSE)
            ax_loss.tick_params(axis="y", colors=ROSE, labelsize=8.5)
            ax_loss.set_ylim(0, 105)
            loss_dts = [d for d, loss in zip(dts, s.ext_loss_pct) if loss > 0]
            loss_vals = [loss for loss in s.ext_loss_pct if loss > 0]
            if loss_dts:
                ax_loss.bar(loss_dts, loss_vals, width=0.0025, color=ROSE, alpha=0.65, label="Потери %")

            lines, labels = ax_ping.get_legend_handles_labels()
            ax_ping.legend(lines, labels, loc="upper left", frameon=True, facecolor=BG_FIG, edgecolor=GRID_COL, fontsize=8.5)
        else:
            ax_ping.text(0.5, 0.5, "Ожидание замеров пинга", transform=ax_ping.transAxes, ha="center", va="center", color=MUTED_COL)

        _format_time_axis(ax_ping, start_dt, end_dt, tz)
        tz_label = getattr(tz, "key", None) or str(tz)
        ax_ping.set_xlabel(f"Время ({tz_label})", fontsize=9.5, color=MUTED_COL)

        fig.savefig(out_path, dpi=180, facecolor=BG_FIG)
    finally:
        plt.close(fig)
    return out_path


def _render_speed_chart(
    summary: ReportSummary,
    out_path: Path,
    tz: ZoneInfo,
    tariff_down_mbps: float | None = None,
    tariff_up_mbps: float | None = None,
) -> Path:
    s = summary.series
    start_dt = datetime.fromtimestamp(summary.start_ts, tz=tz)
    end_dt = datetime.fromtimestamp(summary.end_ts, tz=tz)
    dts = [datetime.fromtimestamp(t, tz=tz) for t in s.speed_ts]

    fig = Figure(figsize=(11.0, 6.2), dpi=180, facecolor=BG_FIG)
    try:
        ax = fig.add_axes([0.08, 0.12, 0.88, 0.71])
        _style_axis(ax)

        down_txt = f"{summary.down_avg_mbps:.1f}" if summary.down_avg_mbps is not None else "n/a"
        up_txt = f"{summary.up_avg_mbps:.1f}" if summary.up_avg_mbps is not None else "n/a"
        colo_txt = f"  •  Cloudflare: {summary.current_colo}" if summary.current_colo else ""

        fig.suptitle(
            "Скорость интернета (Download / Upload, 24ч)",
            x=0.08,
            y=0.95,
            ha="left",
            fontsize=15,
            fontweight="bold",
            color=TEXT_COL,
        )
        fig.text(
            0.08,
            0.89,
            f"Средняя: ↓ {down_txt} Мбит/с  •  ↑ {up_txt} Мбит/с  •  Замеров: {summary.speed_count}{colo_txt}",
            fontsize=10.5,
            color=MUTED_COL,
        )

        if dts:
            ax.plot(dts, s.speed_down, color=SKY, linewidth=2.2, marker="o", markersize=5.5, label="Download (Мбит/с)")
            ax.fill_between(dts, 0, s.speed_down, color=SKY, alpha=0.14)
            ax.plot(dts, s.speed_up, color=VIOLET, linewidth=2.0, marker="s", markersize=4.5, label="Upload (Мбит/с)")
            ax.fill_between(dts, 0, s.speed_up, color=VIOLET, alpha=0.12)

            if summary.week_down_avg_mbps is not None:
                ax.axhline(
                    summary.week_down_avg_mbps,
                    color=SKY,
                    linestyle="--",
                    linewidth=1.1,
                    alpha=0.7,
                    label=f"7-дн. ср. Down ({summary.week_down_avg_mbps:.1f})",
                )
            if tariff_down_mbps is not None:
                ax.axhline(
                    tariff_down_mbps,
                    color=EMERALD,
                    linestyle=":",
                    linewidth=1.3,
                    label=f"Тариф Down ({tariff_down_mbps:.0f})",
                )
            if tariff_up_mbps is not None:
                ax.axhline(
                    tariff_up_mbps,
                    color=AMBER,
                    linestyle=":",
                    linewidth=1.3,
                    label=f"Тариф Up ({tariff_up_mbps:.0f})",
                )

            # Annotate peak and lowest download points
            max_idx = max(range(len(s.speed_down)), key=lambda i: s.speed_down[i])
            min_idx = min(range(len(s.speed_down)), key=lambda i: s.speed_down[i])
            ax.annotate(
                f"max {s.speed_down[max_idx]:.0f}",
                xy=(dts[max_idx], s.speed_down[max_idx]),
                xytext=(0, 8),
                textcoords="offset points",
                ha="center",
                fontsize=8.5,
                fontweight="bold",
                color=SKY,
            )
            if len(s.speed_down) >= 2 and min_idx != max_idx:
                ax.annotate(
                    f"min {s.speed_down[min_idx]:.0f}",
                    xy=(dts[min_idx], s.speed_down[min_idx]),
                    xytext=(0, -14),
                    textcoords="offset points",
                    ha="center",
                    fontsize=8.5,
                    color=AMBER,
                )

            top_candidates = list(s.speed_down) + list(s.speed_up)
            if tariff_down_mbps:
                top_candidates.append(tariff_down_mbps)
            ax.set_ylim(0, max(10.0, max(top_candidates) * 1.18))
            ax.legend(loc="upper left", ncol=2, frameon=True, facecolor=BG_FIG, edgecolor=GRID_COL, fontsize=8.5)
        else:
            ax.set_ylim(0, 100)
            ax.text(
                0.5,
                0.5,
                "Замеров скорости за 24 часа пока нет",
                transform=ax.transAxes,
                ha="center",
                va="center",
                fontsize=12,
                color=MUTED_COL,
            )

        _format_time_axis(ax, start_dt, end_dt, tz)
        ax.set_ylabel("Скорость (Мбит/с)", fontsize=10, color=TEXT_COL)
        tz_label = getattr(tz, "key", None) or str(tz)
        ax.set_xlabel(f"Время ({tz_label})", fontsize=9.5, color=MUTED_COL)

        fig.savefig(out_path, dpi=180, facecolor=BG_FIG)
    finally:
        plt.close(fig)
    return out_path


def _render_dns_weekly_chart(
    summary: ReportSummary,
    out_path: Path,
    tz: ZoneInfo,
) -> Path:
    s = summary.series
    start_dt = datetime.fromtimestamp(summary.start_ts, tz=tz)
    end_dt = datetime.fromtimestamp(summary.end_ts, tz=tz)
    dts = [datetime.fromtimestamp(t, tz=tz) for t in s.ping_ts]

    fig = Figure(figsize=(11.0, 6.2), dpi=180, facecolor=BG_FIG)
    try:
        gs = fig.add_gridspec(2, 2, height_ratios=[1.1, 1.0], hspace=0.38, wspace=0.22, left=0.07, right=0.96, top=0.84, bottom=0.10)
        ax_dns = fig.add_subplot(gs[0, :])
        ax_w_up = fig.add_subplot(gs[1, 0])
        ax_w_spd = fig.add_subplot(gs[1, 1])

        dns_avg_txt = f"{summary.dns_avg_ms:.1f} мс" if summary.dns_avg_ms is not None else "n/a"
        dns_p95_txt = f"{summary.dns_p95_ms:.1f} мс" if summary.dns_p95_ms is not None else "n/a"

        fig.suptitle(
            "DNS-резолв (24ч) и тренд за 7 дней",
            x=0.07,
            y=0.95,
            ha="left",
            fontsize=15,
            fontweight="bold",
            color=TEXT_COL,
        )
        fig.text(
            0.07,
            0.895,
            f"DNS средн.: {dns_avg_txt}  •  DNS p95: {dns_p95_txt}  •  Ошибок DNS: {summary.dns_fail_count}",
            fontsize=10.5,
            color=MUTED_COL,
        )

        # Top: 24h DNS latency
        _style_axis(ax_dns)
        ax_dns.set_ylabel("DNS (мс)", fontsize=9.5, color=TEXT_COL)
        if dts and any(v is not None for v in s.dns_ms):
            dns_vals = _to_nan(s.dns_ms)
            ax_dns.plot(dts, dns_vals, color=EMERALD, linewidth=1.4, label="DNS время отклика")
            valid_dns = [v for v in s.dns_ms if v is not None]
            top_y = max(15.0, max(valid_dns) * 1.2)
            ax_dns.set_ylim(0, top_y)
            fail_dts = [d for d, ok in zip(dts, s.dns_ok) if not ok]
            if fail_dts:
                ax_dns.scatter(fail_dts, [top_y * 0.88] * len(fail_dts), color=ROSE, marker="x", s=36, label="Ошибка DNS", zorder=5)
            ax_dns.legend(loc="upper left", frameon=True, facecolor=BG_FIG, edgecolor=GRID_COL, fontsize=8.5)
        else:
            ax_dns.text(0.5, 0.5, "Нет DNS-замеров за 24ч", transform=ax_dns.transAxes, ha="center", va="center", color=MUTED_COL)
        _format_time_axis(ax_dns, start_dt, end_dt, tz)

        # Bottom-left: 7-day Uptime %
        _style_axis(ax_w_up)
        ax_w_up.set_title("Uptime по дням (7д)", fontsize=10.5, color=TEXT_COL, pad=8)
        days = [b.date_label for b in s.daily_trend]
        uptimes = [b.uptime_pct if b.uptime_pct is not None else 0.0 for b in s.daily_trend]
        has_up = [b.uptime_pct is not None for b in s.daily_trend]
        bar_cols = [EMERALD if (ok and u >= 99.5) else (AMBER if (ok and u >= 95.0) else (ROSE if ok else GRID_COL)) for ok, u in zip(has_up, uptimes)]
        bars = ax_w_up.bar(days, uptimes, color=bar_cols, width=0.55)
        min_up = min((u for ok, u in zip(has_up, uptimes) if ok), default=95.0)
        ax_w_up.set_ylim(max(0.0, min(90.0, min_up - 5.0)), 102.0)
        ax_w_up.set_ylabel("%", fontsize=9)
        for bar, ok, val in zip(bars, has_up, uptimes):
            if ok:
                ax_w_up.text(
                    bar.get_x() + bar.get_width() / 2,
                    min(100.5, val + 0.6),
                    f"{val:.1f}%",
                    ha="center",
                    va="bottom",
                    fontsize=7.5,
                    color=TEXT_COL,
                )

        # Bottom-right: 7-day Speed
        _style_axis(ax_w_spd)
        ax_w_spd.set_title("Средняя скорость по дням (7д)", fontsize=10.5, color=TEXT_COL, pad=8)
        x_idx = list(range(len(days)))
        w = 0.36
        downs = [b.avg_down_mbps or 0.0 for b in s.daily_trend]
        ups = [b.avg_up_mbps or 0.0 for b in s.daily_trend]
        ax_w_spd.bar([i - w / 2 for i in x_idx], downs, width=w, color=SKY, label="Down")
        ax_w_spd.bar([i + w / 2 for i in x_idx], ups, width=w, color=VIOLET, label="Up")
        ax_w_spd.set_xticks(x_idx)
        ax_w_spd.set_xticklabels(days)
        ax_w_spd.set_ylabel("Мбит/с", fontsize=9)
        max_spd = max(downs + ups, default=10.0)
        ax_w_spd.set_ylim(0, max(10.0, max_spd * 1.2))
        ax_w_spd.legend(loc="upper left", frameon=False, fontsize=8.5, ncol=2)

        fig.savefig(out_path, dpi=180, facecolor=BG_FIG)
    finally:
        plt.close(fig)
    return out_path


def render_report_charts(
    summary: ReportSummary,
    output_dir: Path,
    tz: ZoneInfo,
    tariff_down_mbps: float | None = None,
    tariff_up_mbps: float | None = None,
) -> list[Path]:
    """Render the 3 dark-theme PNG charts and return their file paths in order."""
    output_dir.mkdir(parents=True, exist_ok=True)
    _apply_dark_style()
    p1 = _render_uptime_ping_chart(summary, output_dir / "01_uptime_ping.png", tz)
    p2 = _render_speed_chart(
        summary,
        output_dir / "02_speed.png",
        tz,
        tariff_down_mbps=tariff_down_mbps,
        tariff_up_mbps=tariff_up_mbps,
    )
    p3 = _render_dns_weekly_chart(summary, output_dir / "03_dns_weekly.png", tz)
    return [p1, p2, p3]
