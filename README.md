# Home Network Quality Monitor

Lightweight, zero-AI internet quality monitor designed for Raspberry Pi (`systemd --user` + SQLite + Matplotlib + Telegram Bot API).

## Features

- **1-Minute Ping & DNS Probes:** Tracks latency (min/avg/max/p95), jitter, packet loss %, and UDP RFC-1035 DNS resolution time.
- **ISP vs Local Network Outage Detection:** Pings both the local default gateway and external targets (`1.1.1.1`, `8.8.8.8`, `9.9.9.9`) to distinguish ISP outages from local Wi-Fi/router disconnects.
- **Hourly Cloudflare Speedtest:** Pure-Python streaming Download / Upload measurement via `speed.cloudflare.com` (no external speedtest binaries required).
- **External IP Tracking:** Monitors public IP and Cloudflare PoP changes via `/cdn-cgi/trace`.
- **Daily Telegram Report (22:00 local time):** Sends a 3-chart dark-theme PNG album (`01_uptime_ping.png`, `02_speed.png`, `03_dns_weekly.png`) with a deterministic HTML summary caption, 7-day trend comparison, and automatic retry if the connection is down at report time.
- **Outage Recovery Alerts:** Sends a recovery notification when an outage lasts at least `OUTAGE_ALERT_MIN_MINUTES` (default `5` min).
- **Interactive Bot Commands** (restricted to `TELEGRAM_CHAT_ID`):
  - `/status` — live connectivity state, active interface (`eth0`/`wlan0`), latest ping/DNS/speedtest, and 24h uptime
  - `/report` — generate and send the trailing 24h chart album immediately
  - `/speedtest` — run an on-demand Cloudflare speedtest
  - `/help` — list available commands

## Architecture & Storage

- **Persistence:** SQLite in WAL mode (`data/monitor.db`) with automatic 90-day retention pruning (`RETENTION_DAYS`).
- **Charts:** Rendered off-screen with Matplotlib (`Agg`, `DejaVu Sans`) inside `tempfile.TemporaryDirectory` and deleted immediately after Telegram upload.
- **Logging:** Writes to `stdout`/`stderr` (`journald`), keeping `httpx`/`httpcore` at `WARNING` and redacting bot tokens from any error messages.

## Quick Start on Raspberry Pi

1. Install prebuilt Debian packages (recommended to preserve SD card space and avoid building wheels):
   ```bash
   sudo apt-get update
   sudo apt-get install -y python3-matplotlib python3-httpx python3-pil
   ```
2. Clone or deploy the repository into `~/network-monitor`.
3. Create `.env` from `.env.example` and lock down permissions:
   ```bash
   cp .env.example .env
   chmod 600 .env
   ```
   Fill in at least `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.
4. Verify a live probe cycle:
   ```bash
   python3 -m netmon --probe-once
   ```
5. Install and start the `systemd --user` service (enable lingering so it runs across reboots without an active login session):
   ```bash
   loginctl enable-linger "$USER"
   mkdir -p ~/.config/systemd/user
   cp systemd/network-monitor.service ~/.config/systemd/user/
   systemctl --user daemon-reload
   systemctl --user enable --now network-monitor.service
   ```

## Configuration

All settings are loaded from `.env` (or environment variables). See [`.env.example`](.env.example) for defaults:

| Variable | Default | Description |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | — | Bot token from `@BotFather` (required) |
| `TELEGRAM_CHAT_ID` | — | Authorized Telegram chat ID (required) |
| `TIMEZONE` | `Europe/Warsaw` | IANA timezone for schedules and chart timestamps |
| `REPORT_TIME` | `22:00` | Daily report send time (`HH:MM`) |
| `PING_INTERVAL_SEC` | `60` | Interval between ping + DNS probes |
| `SPEEDTEST_INTERVAL_SEC` | `3600` | Interval between Cloudflare speedtests |
| `IP_CHECK_INTERVAL_SEC` | `900` | Interval between external IP trace checks |
| `OUTAGE_ALERT_MIN_MINUTES` | `5` | Minimum outage duration to trigger a recovery alert (`0` disables) |
| `RETENTION_DAYS` | `90` | SQLite retention period in days |
| `PING_TARGETS` | `1.1.1.1,8.8.8.8,9.9.9.9` | Comma-separated external ping targets |
| `GATEWAY_IP` | *(auto)* | Optional override for default gateway IP |
| `DNS_DOMAINS` | `google.com,cloudflare.com` | Domains queried by the UDP DNS latency probe |
| `TARIFF_DOWN_MBPS` / `TARIFF_UP_MBPS` | *(unset)* | Optional nominal ISP plan reference lines on speed charts |

## CLI Modes

- `python3 -m netmon` — run the background daemon
- `python3 -m netmon --probe-once` — run one ping/DNS + IP + speedtest cycle and store results
- `python3 -m netmon --report-now` — render charts and send the 24h report immediately
- `python3 -m netmon --render-sample out/` — render 3 sample PNG charts from synthetic 7-day data

## Deploying from Windows

[`deploy.ps1`](deploy.ps1) syncs code and unit files over SSH without overwriting remote `.env` or `data/`.

Pass parameters directly or store defaults in a gitignored `.deploy.local` file (`DEPLOY_HOST=user@host`, `DEPLOY_DIR=network-monitor`):

```powershell
.\deploy.ps1 -HostName user@raspberrypi -RemoteDir ~/network-monitor
```

## Running Tests

```bash
python -m unittest discover -s tests -v
```

*(Tests depending on `httpx` or `matplotlib` automatically skip if those packages are not installed in the local Python environment, and run in full on Raspberry Pi and CI.)*

## Security Notes

- Never commit `.env`, `.deploy.local`, or `data/*.db` files.
- Bot command handling strictly ignores messages from any chat other than `TELEGRAM_CHAT_ID`.
- Telegram API transport errors are sanitized via `sanitize_error_text` so bot tokens are never written to logs.

## License

[MIT](LICENSE)
