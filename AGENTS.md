# AGENTS.md

Guidance for AI coding agents working in `network-monitor`.

## Project Overview

Lightweight, zero-AI internet quality monitor running continuously on a Raspberry Pi and sending daily visual reports + outage alerts + interactive command replies to Telegram.

### Target Runtime Environment
- **Host:** `<user>@<pi-host>` (Raspberry Pi, `aarch64`, Debian/Raspberry Pi OS, Python `3.12+`)
- **Install directory on Pi:** `~/network-monitor`
- **Service manager:** `systemd --user` unit `network-monitor.service` (`Linger=yes` enabled)
- **Default timezone:** `Europe/Warsaw` (configurable in `.env`, daily report scheduled at `22:00` local time)
- **Logging:** stdout/stderr to `journald` (volatile/capped on SD-card systems)
- **Networking:** Probes follow the kernel default routing table dynamically (supports multi-homed Ethernet + Wi-Fi failover).

## Repository Layout

- `netmon/config.py` — `.env` + `os.environ` configuration loader (`Config.load`).
- `netmon/storage.py` — SQLite WAL persistence (`data/monitor.db`), outage state machine, 90-day retention pruning (`prune_old_data`).
- `netmon/probes.py` — concurrent ICMP ping (`iputils-ping` with `LC_ALL=C`), stdlib UDP RFC-1035 DNS latency probe, `ip route show default` interface/gateway detection, and pure-Python `httpx` Cloudflare speedtest + `/cdn-cgi/trace`.
- `netmon/analytics.py` — 24h & 7-day metric aggregation, outage clipping, deterministic 0–100 scoring & Russian verdict highlights.
- `netmon/charts.py` — dark-theme Matplotlib (`Agg`, `DejaVu Sans`) generator producing 3 PNGs (`01_uptime_ping.png`, `02_speed.png`, `03_dns_weekly.png`).
- `netmon/report.py` — deterministic Telegram HTML formatters (`format_daily_caption` with 1024-char overflow split, `format_status_message`, `format_outage_recovery_message`).
- `netmon/telegram.py` — async Telegram Bot API client (`httpx`) with token-redacted error handling (`sanitize_error_text`).
- `netmon/service.py` — `MonitorService` (`ping_loop`, `ip_loop`, `speedtest_loop`, `report_scheduler_loop`, `retention_loop`, `bot_polling_loop`).
- `netmon/__main__.py` — CLI entrypoint (`--probe-once`, `--report-now`, `--render-sample`, daemon mode).
- `systemd/network-monitor.service` — `systemd --user` unit file (must stay LF line endings).
- `deploy.ps1` — PowerShell deploy script syncing code to Pi without touching `.env` or `data/` (reads `.deploy.local`, `NETMON_DEPLOY_HOST`, or `-HostName`).
- `tests/` — `unittest` suite (`test_probes.py`, `test_analytics.py`, `test_report_and_charts.py`).

## Conventions & Constraints

- **Dependencies on Pi:** Install via Debian `apt` (`python3-matplotlib`, `python3-httpx`, `python3-pil`) rather than building wheels via `pip`, to preserve SD card space and avoid long builds.
- **Secrets:** Never hardcode or commit `.env`, `.deploy.local`, `TELEGRAM_BOT_TOKEN`, or `TELEGRAM_CHAT_ID`. Production `.env` lives only on the Pi (`~/network-monitor/.env`, `chmod 600`).
- **Token-safe logging:** Keep `httpx`/`httpcore` loggers at `WARNING` and always pass transport/API errors through `sanitize_error_text` so `bot<token>` URLs never enter `journald`.
- **Telegram `sendMediaGroup`:** Attach `caption` and `parse_mode="HTML"` **only** on the first media item (`index == 0`), keep visible caption length `<= 1024` chars, and send overflow outage lists as a follow-up `sendMessage`.
- **Charts:** Always use `matplotlib.use("Agg")`, OO `Figure`, `plt.close(fig)` in `finally`, `DejaVu Sans` for Cyrillic labels, and run rendering inside `asyncio.to_thread` so the event loop stays responsive. Temporary PNG files must be created in `tempfile.TemporaryDirectory` so they are removed after sending.
- **Line endings:** `.env` and `systemd/network-monitor.service` on the Pi must use LF (`\n`); `deploy.ps1` normalizes CRLF on upload.

## Common Commands

### Local (Windows)
- Run dependency-free unit tests (`httpx`/`matplotlib` tests auto-skip if not installed locally):
  ```powershell
  python -m unittest discover -s tests -v
  ```
- Deploy code & restart service on Raspberry Pi (preserves remote `.env` and `data/monitor.db`; uses `.deploy.local` or `-HostName`):
  ```powershell
  .\deploy.ps1
  ```

### Remote (Raspberry Pi via SSH)
- Run full test suite (all 11 tests including `probes` & `matplotlib` charts):
  ```bash
  cd ~/network-monitor && python3 -m unittest discover -s tests -v
  ```
- Run a single live probe + speedtest cycle:
  ```bash
  cd ~/network-monitor && python3 -m netmon --probe-once
  ```
- Send a live 24h report immediately:
  ```bash
  cd ~/network-monitor && python3 -m netmon --report-now
  ```
- Render 3 sample PNG charts from synthetic 7-day data:
  ```bash
  cd ~/network-monitor && python3 -m netmon --render-sample /tmp/netmon-sample
  ```
- Check service status and logs:
  ```bash
  systemctl --user status network-monitor.service
  sudo journalctl _SYSTEMD_USER_UNIT=network-monitor.service -n 50 --no-pager
  ```
