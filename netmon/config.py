"""Configuration loader for network-monitor."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo


def _parse_env_file(path: Path) -> dict[str, str]:
    """Parse a simple KEY=VALUE .env file without external dependencies."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and ((val[0] == val[-1] == '"') or (val[0] == val[-1] == "'")):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


def _opt_float(raw: str | None) -> float | None:
    if raw is None or not raw.strip():
        return None
    val = float(raw.strip())
    return val if val > 0 else None


def _parse_report_time(raw: str) -> tuple[int, int]:
    parts = raw.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"REPORT_TIME must be HH:MM, got {raw!r}")
    hour = int(parts[0])
    minute = int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"REPORT_TIME out of range: {raw!r}")
    return hour, minute


@dataclass(frozen=True, slots=True)
class Config:
    """Application runtime configuration."""

    telegram_bot_token: str
    telegram_chat_id: int
    timezone_name: str
    tz: ZoneInfo
    report_hour: int
    report_minute: int
    ping_interval_sec: int
    speedtest_interval_sec: int
    ip_check_interval_sec: int
    outage_alert_min_minutes: int
    retention_days: int
    db_path: Path
    ping_targets: tuple[str, ...]
    gateway_ip: str
    dns_domains: tuple[str, ...]
    tariff_down_mbps: float | None
    tariff_up_mbps: float | None

    @classmethod
    def load(cls, env_path: Path | str | None = ".env", require_telegram: bool = True) -> "Config":
        """Load configuration from .env file overlaid with process environment."""
        file_env = _parse_env_file(Path(env_path)) if env_path else {}

        def get(name: str, default: str = "") -> str:
            if name in os.environ and os.environ[name] != "":
                return os.environ[name]
            return file_env.get(name, default)

        token = get("TELEGRAM_BOT_TOKEN").strip()
        chat_id_raw = get("TELEGRAM_CHAT_ID").strip()
        if require_telegram:
            if not token:
                raise ValueError("TELEGRAM_BOT_TOKEN is required")
            if not chat_id_raw:
                raise ValueError("TELEGRAM_CHAT_ID is required")
        chat_id = int(chat_id_raw) if chat_id_raw else 0

        tz_name = get("TIMEZONE", "Europe/Warsaw").strip() or "Europe/Warsaw"
        tz = ZoneInfo(tz_name)
        report_hour, report_minute = _parse_report_time(get("REPORT_TIME", "22:00"))

        targets = tuple(t.strip() for t in get("PING_TARGETS", "1.1.1.1,8.8.8.8,9.9.9.9").split(",") if t.strip())
        if not targets:
            raise ValueError("PING_TARGETS must contain at least one host")

        domains = tuple(d.strip() for d in get("DNS_DOMAINS", "google.com,cloudflare.com").split(",") if d.strip())
        if not domains:
            domains = ("google.com",)

        db_path = Path(get("DB_PATH", "data/monitor.db").strip() or "data/monitor.db")

        return cls(
            telegram_bot_token=token,
            telegram_chat_id=chat_id,
            timezone_name=tz_name,
            tz=tz,
            report_hour=report_hour,
            report_minute=report_minute,
            ping_interval_sec=max(10, int(get("PING_INTERVAL_SEC", "60"))),
            speedtest_interval_sec=max(60, int(get("SPEEDTEST_INTERVAL_SEC", "3600"))),
            ip_check_interval_sec=max(60, int(get("IP_CHECK_INTERVAL_SEC", "900"))),
            outage_alert_min_minutes=max(0, int(get("OUTAGE_ALERT_MIN_MINUTES", "5"))),
            retention_days=max(1, int(get("RETENTION_DAYS", "90"))),
            db_path=db_path,
            ping_targets=targets,
            gateway_ip=get("GATEWAY_IP", "").strip(),
            dns_domains=domains,
            tariff_down_mbps=_opt_float(get("TARIFF_DOWN_MBPS")),
            tariff_up_mbps=_opt_float(get("TARIFF_UP_MBPS")),
        )
