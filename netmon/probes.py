"""Network probes: ICMP ping, UDP DNS timing, and Cloudflare HTTP speedtest."""

from __future__ import annotations

import asyncio
import os
import random
import re
import socket
import statistics
import struct
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import httpx

from netmon.storage import PingSampleRecord, SpeedTestRecord

_PACKET_LOSS_RE = re.compile(
    r"(\d+)\s+packets transmitted,\s+(\d+)\s+received.*?(\d+(?:\.\d+)?)%\s+packet loss",
    re.IGNORECASE,
)
_RTT_SUMMARY_RE = re.compile(
    r"(?:rtt|round-trip)\s+min/avg/max/(?:mdev|stddev)\s*=\s*"
    r"([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+)\s*ms",
    re.IGNORECASE,
)
_PING_TIME_RE = re.compile(r"time[=<]\s*([\d.]+)\s*ms", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class TargetPingResult:
    host: str
    transmitted: int
    received: int
    loss_pct: float
    rtt_min_ms: float | None
    rtt_avg_ms: float | None
    rtt_max_ms: float | None
    jitter_ms: float | None

    @property
    def up(self) -> bool:
        return self.received > 0


def parse_ping_output(host: str, stdout: str, count: int = 4) -> TargetPingResult:
    """Parse Debian iputils-ping stdout into structured metrics."""
    times = [float(m.group(1)) for m in _PING_TIME_RE.finditer(stdout)]
    loss_match = _PACKET_LOSS_RE.search(stdout)
    rtt_match = _RTT_SUMMARY_RE.search(stdout)

    if loss_match:
        transmitted = int(loss_match.group(1))
        received = int(loss_match.group(2))
        loss_pct = float(loss_match.group(3))
    else:
        transmitted = count
        received = len(times)
        loss_pct = 100.0 if transmitted == 0 else max(0.0, (transmitted - received) * 100.0 / transmitted)

    if rtt_match:
        rtt_min = float(rtt_match.group(1))
        rtt_avg = float(rtt_match.group(2))
        rtt_max = float(rtt_match.group(3))
        mdev = float(rtt_match.group(4))
    elif times:
        rtt_min = min(times)
        rtt_avg = statistics.fmean(times)
        rtt_max = max(times)
        mdev = statistics.pstdev(times) if len(times) > 1 else 0.0
    else:
        rtt_min = rtt_avg = rtt_max = mdev = None

    jitter: float | None
    if len(times) >= 2:
        diffs = [abs(times[i] - times[i - 1]) for i in range(1, len(times))]
        jitter = statistics.fmean(diffs)
    elif received > 0:
        jitter = mdev if mdev is not None else 0.0
    else:
        jitter = None

    return TargetPingResult(
        host=host,
        transmitted=transmitted,
        received=received,
        loss_pct=round(loss_pct, 2),
        rtt_min_ms=round(rtt_min, 2) if rtt_min is not None else None,
        rtt_avg_ms=round(rtt_avg, 2) if rtt_avg is not None else None,
        rtt_max_ms=round(rtt_max, 2) if rtt_max is not None else None,
        jitter_ms=round(jitter, 2) if jitter is not None else None,
    )


def parse_default_route_interface(stdout: str) -> str | None:
    """Parse `ip route show default` output and return the active interface summary."""
    candidates: list[tuple[int, str, str | None]] = []
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line.startswith("default"):
            continue
        dev_match = re.search(r"\bdev\s+(\S+)", line)
        if not dev_match:
            continue
        iface = dev_match.group(1)
        src_match = re.search(r"\bsrc\s+(\d+\.\d+\.\d+\.\d+)\b", line)
        src_ip = src_match.group(1) if src_match else None
        metric_match = re.search(r"\bmetric\s+(\d+)\b", line)
        metric = int(metric_match.group(1)) if metric_match else 0
        candidates.append((metric, iface, src_ip))

    if not candidates:
        return None

    _, iface, src_ip = min(candidates, key=lambda item: item[0])
    if iface.startswith(("eth", "en")):
        kind = "Ethernet"
    elif iface.startswith(("wlan", "wl")):
        kind = "Wi-Fi"
    else:
        kind = None

    details = [p for p in (kind, src_ip) if p]
    return f"{iface} ({', '.join(details)})" if details else iface


async def detect_active_interface() -> str | None:
    """Detect the currently preferred outbound network interface on Linux."""
    if sys.platform.startswith("linux"):
        try:
            proc = await asyncio.create_subprocess_exec(
                "ip",
                "route",
                "show",
                "default",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=3.0)
            return parse_default_route_interface(out.decode("utf-8", errors="replace"))
        except Exception:
            return None
    return None


async def detect_gateway_ip(configured_ip: str = "") -> str:
    """Return configured gateway IP or auto-detect default Linux gateway."""
    if configured_ip.strip():
        return configured_ip.strip()
    if sys.platform.startswith("linux"):
        try:
            proc = await asyncio.create_subprocess_exec(
                "ip",
                "route",
                "show",
                "default",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=3.0)
            text = out.decode("utf-8", errors="replace")
            match = re.search(r"\bvia\s+(\d+\.\d+\.\d+\.\d+)\b", text)
            if match:
                return match.group(1)
        except Exception:
            pass
    return "192.168.1.1"


async def _ping_host(host: str, count: int = 4) -> TargetPingResult:
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    cmd = ["ping", "-c", str(count), "-W", "2", "-i", "0.2", host]
    if sys.platform.startswith("win"):
        cmd = ["ping", "-n", str(count), "-w", "2000", host]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=12.0)
        return parse_ping_output(host, out.decode("utf-8", errors="replace"), count=count)
    except Exception:
        return TargetPingResult(
            host=host,
            transmitted=count,
            received=0,
            loss_pct=100.0,
            rtt_min_ms=None,
            rtt_avg_ms=None,
            rtt_max_ms=None,
            jitter_ms=None,
        )


def classify_probe_status(gateway_up: bool, ext_up: bool) -> str:
    """Classify connectivity status into 'up', 'isp_down', or 'local_down'."""
    if ext_up:
        return "up"
    if gateway_up:
        return "isp_down"
    return "local_down"


def _build_dns_query(domain: str, tx_id: int) -> bytes:
    header = struct.pack("!HHHHHH", tx_id, 0x0100, 1, 0, 0, 0)
    labels = b"".join(
        bytes([len(part)]) + part.encode("ascii")
        for part in domain.strip(".").split(".")
        if part
    )
    return header + labels + b"\x00" + struct.pack("!HH", 1, 1)


def _get_nameserver() -> str:
    resolv = Path("/etc/resolv.conf")
    if resolv.is_file():
        for line in resolv.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line.startswith("nameserver"):
                parts = line.split()
                if len(parts) >= 2 and ":" not in parts[1]:
                    return parts[1]
    return "1.1.1.1"


def _udp_dns_query_sync(domain: str, server: str, timeout: float = 2.5) -> tuple[bool, float | None]:
    tx_id = random.randint(0, 65535)
    packet = _build_dns_query(domain, tx_id)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    t0 = time.perf_counter()
    try:
        sock.sendto(packet, (server, 53))
        data, _ = sock.recvfrom(1024)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if len(data) < 12:
            return False, None
        resp_id, flags, _, ancount, _, _ = struct.unpack("!HHHHHH", data[:12])
        rcode = flags & 0x0F
        if resp_id != tx_id or rcode != 0 or ancount == 0:
            return False, None
        return True, round(elapsed_ms, 2)
    except OSError:
        return False, None
    finally:
        sock.close()


async def run_dns_probe(domains: Sequence[str]) -> tuple[bool, float | None]:
    """Measure DNS A-record resolution latency against the system resolver (or 1.1.1.1)."""
    server = _get_nameserver()
    latencies: list[float] = []
    for domain in domains:
        ok, ms = await asyncio.to_thread(_udp_dns_query_sync, domain, server)
        if ok and ms is not None:
            latencies.append(ms)
    if not latencies:
        return False, None
    return True, round(statistics.fmean(latencies), 2)


async def run_network_probe(
    gateway_ip: str,
    targets: Sequence[str],
    dns_domains: Sequence[str],
    ts: int | None = None,
) -> PingSampleRecord:
    """Run gateway ping, external pings, and DNS probe concurrently."""
    probe_ts = int(ts if ts is not None else time.time())
    gw_task = _ping_host(gateway_ip)
    ext_tasks = [_ping_host(host) for host in targets]
    dns_task = run_dns_probe(dns_domains)

    results = await asyncio.gather(gw_task, dns_task, *ext_tasks)
    gw_res: TargetPingResult = results[0]
    dns_ok, dns_ms = results[1]
    ext_results: list[TargetPingResult] = list(results[2:])

    ext_up = any(r.up for r in ext_results)
    up_ext = [r for r in ext_results if r.up and r.rtt_avg_ms is not None]

    total_tx = sum(r.transmitted for r in ext_results)
    total_rx = sum(r.received for r in ext_results)
    ext_loss_pct = round(100.0 * (total_tx - total_rx) / total_tx, 2) if total_tx > 0 else 100.0

    ext_min = round(min(r.rtt_min_ms for r in up_ext if r.rtt_min_ms is not None), 2) if up_ext else None
    ext_avg = round(statistics.fmean(r.rtt_avg_ms for r in up_ext if r.rtt_avg_ms is not None), 2) if up_ext else None
    ext_max = round(max(r.rtt_max_ms for r in up_ext if r.rtt_max_ms is not None), 2) if up_ext else None
    jitters = [r.jitter_ms for r in up_ext if r.jitter_ms is not None]
    ext_jitter = round(statistics.fmean(jitters), 2) if jitters else None

    status = classify_probe_status(gw_res.up, ext_up)
    targets_payload = {
        r.host: {
            "rx": r.received,
            "tx": r.transmitted,
            "loss": r.loss_pct,
            "avg": r.rtt_avg_ms,
            "jitter": r.jitter_ms,
        }
        for r in ext_results
    }

    return PingSampleRecord(
        ts=probe_ts,
        status=status,
        gateway_ip=gateway_ip,
        gateway_up=gw_res.up,
        gateway_rtt_ms=gw_res.rtt_avg_ms,
        gateway_loss_pct=gw_res.loss_pct,
        ext_up=ext_up,
        ext_rtt_min_ms=ext_min,
        ext_rtt_avg_ms=ext_avg,
        ext_rtt_max_ms=ext_max,
        ext_jitter_ms=ext_jitter,
        ext_loss_pct=ext_loss_pct,
        dns_ok=dns_ok,
        dns_ms=dns_ms,
        targets=targets_payload,
    )


async def fetch_cloudflare_trace(client: httpx.AsyncClient | None = None) -> tuple[str | None, str | None]:
    """Fetch public IP and Cloudflare PoP code from /cdn-cgi/trace."""
    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=httpx.Timeout(5.0))
    try:
        resp = await client.get("https://speed.cloudflare.com/cdn-cgi/trace")
        resp.raise_for_status()
        kv: dict[str, str] = {}
        for line in resp.text.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                kv[k.strip()] = v.strip()
        return kv.get("ip"), kv.get("colo")
    except Exception:
        return None, None
    finally:
        if owns_client:
            await client.aclose()


async def run_cloudflare_speedtest(ts: int | None = None) -> SpeedTestRecord:
    """Measure Download, Upload, and HTTPS latency against speed.cloudflare.com."""
    test_ts = int(ts if ts is not None else time.time())
    timeout = httpx.Timeout(connect=5.0, read=15.0, write=15.0, pool=5.0)
    headers = {"User-Agent": "network-monitor/0.1"}

    try:
        async with httpx.AsyncClient(timeout=timeout, headers=headers) as client:
            public_ip, colo = await fetch_cloudflare_trace(client)

            # 1. Measure unloaded HTTPS RTT (3 small requests, median)
            latencies: list[float] = []
            for _ in range(3):
                t0 = time.perf_counter()
                r = await client.get("https://speed.cloudflare.com/__down?bytes=0")
                r.raise_for_status()
                latencies.append((time.perf_counter() - t0) * 1000.0)
            latency_ms = round(statistics.median(latencies), 2) if latencies else None

            # 2. Warmup download (100 KB) to establish TCP/TLS window
            async with client.stream("GET", "https://speed.cloudflare.com/__down?bytes=100000") as r:
                r.raise_for_status()
                async for _ in r.aiter_bytes(65536):
                    pass

            # 3. Progressive download stages; stop when cumulative transfer > 10s
            down_mbps_stages: list[float] = []
            down_total_elapsed = 0.0
            for size in (1_000_000, 5_000_000, 10_000_000, 25_000_000):
                if down_total_elapsed > 10.0:
                    break
                received_bytes = 0
                async with client.stream("GET", f"https://speed.cloudflare.com/__down?bytes={size}") as r:
                    r.raise_for_status()
                    t_start = time.perf_counter()
                    async for chunk in r.aiter_bytes(65536):
                        received_bytes += len(chunk)
                    elapsed = max(0.001, time.perf_counter() - t_start)
                down_total_elapsed += elapsed
                mbps = (received_bytes * 8.0) / (elapsed * 1_000_000.0)
                down_mbps_stages.append(mbps)
                if elapsed > 6.0:
                    break

            # 4. Progressive upload stages; stop when cumulative upload > 9s
            up_mbps_stages: list[float] = []
            up_total_elapsed = 0.0
            for size in (500_000, 2_000_000, 5_000_000, 10_000_000):
                if up_total_elapsed > 9.0:
                    break
                payload = b"\x00" * size
                t_start = time.perf_counter()
                r = await client.post("https://speed.cloudflare.com/__up", content=payload)
                elapsed = max(0.001, time.perf_counter() - t_start)
                r.raise_for_status()
                up_total_elapsed += elapsed
                mbps = (size * 8.0) / (elapsed * 1_000_000.0)
                up_mbps_stages.append(mbps)
                if elapsed > 5.0:
                    break

            if not down_mbps_stages or not up_mbps_stages:
                return SpeedTestRecord(
                    ts=test_ts,
                    ok=False,
                    download_mbps=None,
                    upload_mbps=None,
                    latency_ms=latency_ms,
                    colo=colo,
                    public_ip=public_ip,
                    error="Incomplete speedtest stages",
                )

            # Use the largest sustained stage (last completed stage, which avoids slow-start bias)
            download_mbps = round(down_mbps_stages[-1], 2)
            upload_mbps = round(up_mbps_stages[-1], 2)

            return SpeedTestRecord(
                ts=test_ts,
                ok=True,
                download_mbps=download_mbps,
                upload_mbps=upload_mbps,
                latency_ms=latency_ms,
                colo=colo,
                public_ip=public_ip,
                error=None,
            )
    except Exception as exc:
        return SpeedTestRecord(
            ts=test_ts,
            ok=False,
            download_mbps=None,
            upload_mbps=None,
            latency_ms=None,
            colo=None,
            public_ip=None,
            error=f"{type(exc).__name__}: {exc}",
        )
