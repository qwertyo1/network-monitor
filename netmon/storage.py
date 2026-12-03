"""SQLite persistence layer for network-monitor."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS ping_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    status TEXT NOT NULL,
    gateway_ip TEXT NOT NULL,
    gateway_up INTEGER NOT NULL,
    gateway_rtt_ms REAL,
    gateway_loss_pct REAL NOT NULL,
    ext_up INTEGER NOT NULL,
    ext_rtt_min_ms REAL,
    ext_rtt_avg_ms REAL,
    ext_rtt_max_ms REAL,
    ext_jitter_ms REAL,
    ext_loss_pct REAL NOT NULL,
    dns_ok INTEGER NOT NULL,
    dns_ms REAL,
    targets_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ping_samples_ts ON ping_samples(ts);

CREATE TABLE IF NOT EXISTS speed_tests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    ok INTEGER NOT NULL,
    download_mbps REAL,
    upload_mbps REAL,
    latency_ms REAL,
    colo TEXT,
    public_ip TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_speed_tests_ts ON speed_tests(ts);

CREATE TABLE IF NOT EXISTS ip_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    public_ip TEXT NOT NULL,
    prev_ip TEXT,
    colo TEXT
);
CREATE INDEX IF NOT EXISTS idx_ip_events_ts ON ip_events(ts);

CREATE TABLE IF NOT EXISTS outages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    start_ts INTEGER NOT NULL,
    end_ts INTEGER,
    cause TEXT NOT NULL,
    notified INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_outages_start_ts ON outages(start_ts);
CREATE INDEX IF NOT EXISTS idx_outages_open ON outages(end_ts);

CREATE TABLE IF NOT EXISTS report_runs (
    report_date TEXT PRIMARY KEY,
    sent_ts INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS kv_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


@dataclass(frozen=True, slots=True)
class PingSampleRecord:
    ts: int
    status: str  # 'up' | 'isp_down' | 'local_down'
    gateway_ip: str
    gateway_up: bool
    gateway_rtt_ms: float | None
    gateway_loss_pct: float
    ext_up: bool
    ext_rtt_min_ms: float | None
    ext_rtt_avg_ms: float | None
    ext_rtt_max_ms: float | None
    ext_jitter_ms: float | None
    ext_loss_pct: float
    dns_ok: bool
    dns_ms: float | None
    targets: dict[str, Any]


@dataclass(frozen=True, slots=True)
class SpeedTestRecord:
    ts: int
    ok: bool
    download_mbps: float | None
    upload_mbps: float | None
    latency_ms: float | None
    colo: str | None
    public_ip: str | None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class OutageRecord:
    id: int
    start_ts: int
    end_ts: int | None
    cause: str  # 'isp' | 'local'
    notified: bool


class Storage:
    """Thread-safe-per-call SQLite repository in WAL mode."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA busy_timeout=5000;")
        self._conn.executescript(SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def insert_ping_sample(self, sample: PingSampleRecord) -> None:
        self._conn.execute(
            """
            INSERT INTO ping_samples (
                ts, status, gateway_ip, gateway_up, gateway_rtt_ms, gateway_loss_pct,
                ext_up, ext_rtt_min_ms, ext_rtt_avg_ms, ext_rtt_max_ms, ext_jitter_ms,
                ext_loss_pct, dns_ok, dns_ms, targets_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(sample.ts),
                sample.status,
                sample.gateway_ip,
                1 if sample.gateway_up else 0,
                sample.gateway_rtt_ms,
                sample.gateway_loss_pct,
                1 if sample.ext_up else 0,
                sample.ext_rtt_min_ms,
                sample.ext_rtt_avg_ms,
                sample.ext_rtt_max_ms,
                sample.ext_jitter_ms,
                sample.ext_loss_pct,
                1 if sample.dns_ok else 0,
                sample.dns_ms,
                json.dumps(sample.targets, separators=(",", ":")),
            ),
        )
        self._conn.commit()

    def insert_speed_test(self, rec: SpeedTestRecord) -> None:
        self._conn.execute(
            """
            INSERT INTO speed_tests (
                ts, ok, download_mbps, upload_mbps, latency_ms, colo, public_ip, error
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(rec.ts),
                1 if rec.ok else 0,
                rec.download_mbps,
                rec.upload_mbps,
                rec.latency_ms,
                rec.colo,
                rec.public_ip,
                rec.error,
            ),
        )
        self._conn.commit()

    def record_public_ip(self, ts: int, public_ip: str, colo: str | None) -> bool:
        """Record public IP if changed from previous known value. Returns True if changed."""
        if not public_ip:
            return False
        prev = self.get_state("last_public_ip")
        if colo:
            self.set_state("last_colo", colo)
        if prev == public_ip:
            return False
        self._conn.execute(
            "INSERT INTO ip_events (ts, public_ip, prev_ip, colo) VALUES (?, ?, ?, ?)",
            (int(ts), public_ip, prev, colo),
        )
        self._conn.execute(
            "INSERT INTO kv_state (key, value) VALUES ('last_public_ip', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (public_ip,),
        )
        self._conn.commit()
        return prev is not None

    def update_outage_state(self, ts: int, status: str) -> OutageRecord | None:
        """Update open outage state based on current probe status.

        Returns a closed OutageRecord when an ongoing outage ends (status becomes 'up').
        """
        open_row = self._conn.execute(
            "SELECT id, start_ts, end_ts, cause, notified FROM outages WHERE end_ts IS NULL ORDER BY id DESC LIMIT 1"
        ).fetchone()

        if status == "up":
            if open_row is None:
                return None
            self._conn.execute("UPDATE outages SET end_ts = ? WHERE id = ?", (int(ts), open_row["id"]))
            self._conn.commit()
            return OutageRecord(
                id=int(open_row["id"]),
                start_ts=int(open_row["start_ts"]),
                end_ts=int(ts),
                cause=str(open_row["cause"]),
                notified=bool(open_row["notified"]),
            )

        cause = "local" if status == "local_down" else "isp"
        if open_row is None:
            self._conn.execute(
                "INSERT INTO outages (start_ts, end_ts, cause, notified) VALUES (?, NULL, ?, 0)",
                (int(ts), cause),
            )
            self._conn.commit()
        elif open_row["cause"] != cause and cause == "local":
            # Escalate to local if local connectivity also dropped during an ongoing outage.
            self._conn.execute("UPDATE outages SET cause = ? WHERE id = ?", (cause, open_row["id"]))
            self._conn.commit()
        return None

    def mark_outage_notified(self, outage_id: int) -> None:
        self._conn.execute("UPDATE outages SET notified = 1 WHERE id = ?", (outage_id,))
        self._conn.commit()

    def get_open_outage(self) -> OutageRecord | None:
        row = self._conn.execute(
            "SELECT id, start_ts, end_ts, cause, notified FROM outages WHERE end_ts IS NULL ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not row:
            return None
        return OutageRecord(
            id=int(row["id"]),
            start_ts=int(row["start_ts"]),
            end_ts=None,
            cause=str(row["cause"]),
            notified=bool(row["notified"]),
        )

    def get_ping_samples(self, start_ts: int, end_ts: int) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM ping_samples WHERE ts >= ? AND ts <= ? ORDER BY ts ASC",
            (int(start_ts), int(end_ts)),
        ).fetchall()

    def get_latest_ping_sample(self) -> sqlite3.Row | None:
        return self._conn.execute("SELECT * FROM ping_samples ORDER BY ts DESC LIMIT 1").fetchone()

    def get_speed_tests(self, start_ts: int, end_ts: int) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM speed_tests WHERE ts >= ? AND ts <= ? ORDER BY ts ASC",
            (int(start_ts), int(end_ts)),
        ).fetchall()

    def get_latest_speed_test(self, ok_only: bool = True) -> sqlite3.Row | None:
        query = "SELECT * FROM speed_tests " + ("WHERE ok = 1 " if ok_only else "") + "ORDER BY ts DESC LIMIT 1"
        return self._conn.execute(query).fetchone()

    def get_outages_overlapping(self, start_ts: int, end_ts: int) -> list[OutageRecord]:
        rows = self._conn.execute(
            """
            SELECT id, start_ts, end_ts, cause, notified
            FROM outages
            WHERE start_ts <= ? AND (end_ts IS NULL OR end_ts >= ?)
            ORDER BY start_ts ASC
            """,
            (int(end_ts), int(start_ts)),
        ).fetchall()
        return [
            OutageRecord(
                id=int(r["id"]),
                start_ts=int(r["start_ts"]),
                end_ts=int(r["end_ts"]) if r["end_ts"] is not None else None,
                cause=str(r["cause"]),
                notified=bool(r["notified"]),
            )
            for r in rows
        ]

    def get_ip_events(self, start_ts: int, end_ts: int) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM ip_events WHERE ts >= ? AND ts <= ? ORDER BY ts ASC",
            (int(start_ts), int(end_ts)),
        ).fetchall()

    def is_report_sent(self, report_date: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM report_runs WHERE report_date = ?", (report_date,)
        ).fetchone()
        return row is not None

    def mark_report_sent(self, report_date: str, sent_ts: int) -> None:
        self._conn.execute(
            "INSERT INTO report_runs (report_date, sent_ts) VALUES (?, ?) "
            "ON CONFLICT(report_date) DO UPDATE SET sent_ts=excluded.sent_ts",
            (report_date, int(sent_ts)),
        )
        self._conn.commit()

    def get_state(self, key: str, default: str | None = None) -> str | None:
        row = self._conn.execute("SELECT value FROM kv_state WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def set_state(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO kv_state (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self._conn.commit()

    def prune_old_data(self, now_ts: int, retention_days: int) -> int:
        cutoff = int(now_ts) - int(retention_days) * 86400
        cur = self._conn.cursor()
        deleted = 0
        for table in ("ping_samples", "speed_tests", "ip_events"):
            cur.execute(f"DELETE FROM {table} WHERE ts < ?", (cutoff,))
            deleted += cur.rowcount
        cur.execute("DELETE FROM outages WHERE end_ts IS NOT NULL AND end_ts < ?", (cutoff,))
        deleted += cur.rowcount
        self._conn.commit()
        return deleted
