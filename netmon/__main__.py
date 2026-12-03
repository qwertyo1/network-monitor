"""CLI entrypoint for Home Network Quality Monitor."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sys
import time
from pathlib import Path

from netmon.analytics import build_report_summary
from netmon.charts import render_report_charts
from netmon.config import Config
from netmon.service import MonitorService, generate_sample_database
from netmon.storage import Storage
from netmon.telegram import TelegramClient


def _configure_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    # Keep httpx from logging full request URLs (which contain the bot token)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


async def _run_async(args: argparse.Namespace) -> int:
    if args.render_sample:
        out_dir = Path(args.render_sample)
        config = Config.load(args.env, require_telegram=False)
        storage = Storage(":memory:")
        try:
            now_ts = int(time.time())
            generate_sample_database(storage, now_ts)
            summary = build_report_summary(storage, now_ts, config.tz)
            paths = render_report_charts(
                summary,
                out_dir,
                config.tz,
                tariff_down_mbps=config.tariff_down_mbps,
                tariff_up_mbps=config.tariff_up_mbps,
            )
            for p in paths:
                print(p)
        finally:
            storage.close()
        return 0

    config = Config.load(args.env, require_telegram=not args.probe_once)
    storage = Storage(config.db_path)
    telegram = TelegramClient(config.telegram_bot_token) if config.telegram_bot_token else None
    service = MonitorService(config, storage, telegram)

    try:
        if args.probe_once:
            res = await service.run_once()
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("speed_ok") or res.get("status") == "up" else 1

        if args.report_now:
            await service.init()
            await service.send_daily_report()
            print("Report sent successfully.")
            return 0

        loop = asyncio.get_running_loop()
        for sig_name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                try:
                    loop.add_signal_handler(sig, service.request_stop)
                except NotImplementedError:
                    pass

        await service.run_forever()
        return 0
    finally:
        if telegram is not None:
            await telegram.aclose()
        storage.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Home Network Quality Monitor")
    parser.add_argument("--env", default=".env", help="Path to .env file (default: .env)")
    parser.add_argument("--probe-once", action="store_true", help="Run one probe + speedtest cycle and exit")
    parser.add_argument("--report-now", action="store_true", help="Send trailing 24h report to Telegram and exit")
    parser.add_argument("--render-sample", metavar="DIR", help="Render 3 sample PNG charts from synthetic data")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    args = parser.parse_args(argv)

    _configure_logging(verbose=args.verbose)
    try:
        return asyncio.run(_run_async(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
