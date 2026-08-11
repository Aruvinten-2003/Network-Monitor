"""Standalone psutil agent that reports authorized host metrics to the server."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import platform
import socket
import ssl
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import psutil
from dotenv import load_dotenv


AGENT_VERSION = "1.0.0"
LOGGER = logging.getLogger("network-monitor-agent")


def _as_bool(value: str | None, default: bool = True) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _default_disk_path() -> str:
    return Path.home().anchor or "/"


@dataclass(frozen=True, slots=True)
class AgentConfig:
    server_url: str
    device_id: str
    api_token: str
    interval_seconds: float = 60.0
    sample_interval_seconds: float = 0.25
    request_timeout_seconds: float = 15.0
    disk_path: str = ""
    interface: str | None = None
    verify_tls: bool = True
    ca_file: str | None = None

    def __post_init__(self) -> None:
        parsed = urlparse(self.server_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Server URL must be an absolute http:// or https:// URL")
        if not self.device_id.strip():
            raise ValueError("Device ID is required")
        if not self.api_token:
            raise ValueError("Agent API token is required")
        if self.interval_seconds < 5:
            raise ValueError("Agent interval must be at least 5 seconds")
        if self.sample_interval_seconds < 0:
            raise ValueError("Sample interval cannot be negative")
        if self.request_timeout_seconds <= 0:
            raise ValueError("Request timeout must be greater than zero")
        if not self.disk_path:
            object.__setattr__(self, "disk_path", _default_disk_path())

    @property
    def endpoint(self) -> str:
        return f"{self.server_url.rstrip('/')}/api/agent/metrics"

    @classmethod
    def from_environment(cls) -> "AgentConfig":
        project_env = Path(__file__).resolve().parents[1] / ".env"
        load_dotenv(project_env)
        token = (
            os.getenv("NETWORK_MONITOR_AGENT_TOKEN")
            or os.getenv("AGENT_API_TOKEN")
            or os.getenv("COOKIE_SECRET")
            or ""
        )
        return cls(
            server_url=os.getenv("NETWORK_MONITOR_URL", "http://127.0.0.1:8888"),
            device_id=os.getenv("NETWORK_MONITOR_DEVICE_ID", ""),
            api_token=token,
            interval_seconds=float(os.getenv("NETWORK_MONITOR_AGENT_INTERVAL", "60")),
            sample_interval_seconds=float(os.getenv("NETWORK_MONITOR_AGENT_SAMPLE_INTERVAL", "0.25")),
            request_timeout_seconds=float(os.getenv("NETWORK_MONITOR_AGENT_TIMEOUT", "15")),
            disk_path=os.getenv("NETWORK_MONITOR_DISK_PATH", _default_disk_path()),
            interface=os.getenv("NETWORK_MONITOR_INTERFACE") or None,
            verify_tls=_as_bool(os.getenv("NETWORK_MONITOR_VERIFY_TLS"), default=True),
            ca_file=os.getenv("NETWORK_MONITOR_CA_FILE") or None,
        )


class HostMetricsCollector:
    """Collect CPU, memory, disk, uptime, and network counters with psutil."""

    def __init__(
        self,
        *,
        disk_path: str | None = None,
        interface: str | None = None,
        sample_interval_seconds: float = 0.25,
    ) -> None:
        self.disk_path = disk_path or _default_disk_path()
        self.interface = interface
        self.sample_interval_seconds = max(0.0, float(sample_interval_seconds))
        self._previous_network: tuple[float, Any] | None = None

    async def collect(self) -> dict[str, float]:
        return await asyncio.to_thread(self._collect_sync)

    def _collect_sync(self) -> dict[str, float]:
        cpu_percent = psutil.cpu_percent(interval=self.sample_interval_seconds)
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage(self.disk_path)
        counters = self._network_counters()
        captured_at = time.monotonic()

        upload_rate = 0.0
        download_rate = 0.0
        if self._previous_network is not None:
            previous_at, previous = self._previous_network
            elapsed = max(captured_at - previous_at, 0.001)
            upload_rate = max(0, counters.bytes_sent - previous.bytes_sent) / elapsed
            download_rate = max(0, counters.bytes_recv - previous.bytes_recv) / elapsed
        self._previous_network = (captured_at, counters)

        return {
            "cpu_percent": float(cpu_percent),
            "memory_percent": float(memory.percent),
            "memory_used_bytes": float(memory.used),
            "memory_available_bytes": float(memory.available),
            "disk_percent": float(disk.percent),
            "disk_used_bytes": float(disk.used),
            "disk_free_bytes": float(disk.free),
            "uptime_seconds": float(max(0.0, time.time() - psutil.boot_time())),
            "bytes_sent_total": float(counters.bytes_sent),
            "bytes_received_total": float(counters.bytes_recv),
            "packets_sent_total": float(counters.packets_sent),
            "packets_received_total": float(counters.packets_recv),
            "network_errors_in": float(counters.errin),
            "network_errors_out": float(counters.errout),
            "network_drops_in": float(counters.dropin),
            "network_drops_out": float(counters.dropout),
            "upload_bytes_per_second": float(upload_rate),
            "download_bytes_per_second": float(download_rate),
            "upload_mbps": float(upload_rate * 8 / 1_000_000),
            "download_mbps": float(download_rate * 8 / 1_000_000),
        }

    def _network_counters(self) -> Any:
        if not self.interface:
            counters = psutil.net_io_counters(pernic=False)
            if counters is None:
                raise RuntimeError("Network counters are unavailable")
            return counters
        interfaces = psutil.net_io_counters(pernic=True)
        if self.interface not in interfaces:
            raise ValueError(f"Network interface '{self.interface}' was not found")
        return interfaces[self.interface]


class NetworkMonitorAgent:
    """Send collected host metrics to one Network Monitor device record."""

    def __init__(
        self,
        config: AgentConfig,
        collector: HostMetricsCollector | None = None,
    ) -> None:
        self.config = config
        self.collector = collector or HostMetricsCollector(
            disk_path=config.disk_path,
            interface=config.interface,
            sample_interval_seconds=config.sample_interval_seconds,
        )
        self.hostname = socket.gethostname()

    async def report_once(self) -> dict[str, Any]:
        metrics = await self.collector.collect()
        payload = {
            "device_id": self.config.device_id,
            "hostname": self.hostname,
            "platform": platform.platform(),
            "agent_version": AGENT_VERSION,
            "interface": self.config.interface,
            "sent_at": datetime.now(timezone.utc).isoformat(),
            "metrics": metrics,
        }
        return await asyncio.to_thread(self._post_payload, payload)

    async def run_forever(self) -> None:
        failures = 0
        while True:
            started = time.monotonic()
            try:
                response = await self.report_once()
                failures = 0
                LOGGER.info(
                    "Metrics accepted for device %s at %s",
                    self.config.device_id,
                    response.get("server_time", "unknown time"),
                )
            except asyncio.CancelledError:
                raise
            except Exception as error:
                failures += 1
                LOGGER.error("Metric report failed: %s", error)

            normal_delay = max(0.0, self.config.interval_seconds - (time.monotonic() - started))
            retry_delay = min(self.config.interval_seconds, 2 ** min(failures, 6))
            await asyncio.sleep(retry_delay if failures else normal_delay)

    def _post_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(
            self.config.endpoint,
            data=body,
            method="POST",
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {self.config.api_token}",
                "Content-Type": "application/json",
                "User-Agent": f"NetworkMonitorAgent/{AGENT_VERSION}",
            },
        )
        context: ssl.SSLContext | None = None
        if self.config.endpoint.startswith("https://"):
            if self.config.verify_tls:
                context = ssl.create_default_context(cafile=self.config.ca_file)
            else:
                context = ssl._create_unverified_context()  # noqa: SLF001

        try:
            with urllib.request.urlopen(
                request,
                timeout=self.config.request_timeout_seconds,
                context=context,
            ) as response:
                response_body = response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Server rejected metrics ({error.code}): {detail[:300]}") from error
        except urllib.error.URLError as error:
            raise RuntimeError(f"Unable to reach Network Monitor: {error.reason}") from error

        parsed = json.loads(response_body) if response_body else {}
        if not isinstance(parsed, dict):
            raise RuntimeError("Server returned an invalid response")
        return parsed


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Network Monitor psutil host agent")
    parser.add_argument("--once", action="store_true", help="Collect and report one sample, then exit")
    parser.add_argument("--server-url", help="Network Monitor base URL")
    parser.add_argument("--device-id", help="Device record ID shown in the website")
    parser.add_argument("--token", help="Agent bearer token (prefer the environment variable)")
    parser.add_argument("--interval", type=float, help="Reporting interval in seconds")
    parser.add_argument("--sample-interval", type=float, help="CPU sampling interval in seconds")
    parser.add_argument("--disk-path", help="Disk path to monitor")
    parser.add_argument("--interface", help="Network interface to monitor")
    parser.add_argument("--ca-file", help="Custom CA certificate file for HTTPS")
    parser.add_argument("--insecure", action="store_true", help="Disable HTTPS certificate verification")
    parser.add_argument("--verbose", action="store_true")
    return parser


def _config_from_args(args: argparse.Namespace) -> AgentConfig:
    project_env = Path(__file__).resolve().parents[1] / ".env"
    load_dotenv(project_env)
    environment_token = (
        os.getenv("NETWORK_MONITOR_AGENT_TOKEN")
        or os.getenv("AGENT_API_TOKEN")
        or os.getenv("COOKIE_SECRET")
        or ""
    )
    return AgentConfig(
        server_url=args.server_url or os.getenv("NETWORK_MONITOR_URL", "http://127.0.0.1:8888"),
        device_id=args.device_id or os.getenv("NETWORK_MONITOR_DEVICE_ID", ""),
        api_token=args.token or environment_token,
        interval_seconds=args.interval or float(os.getenv("NETWORK_MONITOR_AGENT_INTERVAL", "60")),
        sample_interval_seconds=(
            args.sample_interval
            if args.sample_interval is not None
            else float(os.getenv("NETWORK_MONITOR_AGENT_SAMPLE_INTERVAL", "0.25"))
        ),
        request_timeout_seconds=float(os.getenv("NETWORK_MONITOR_AGENT_TIMEOUT", "15")),
        disk_path=args.disk_path or os.getenv("NETWORK_MONITOR_DISK_PATH", _default_disk_path()),
        interface=args.interface or os.getenv("NETWORK_MONITOR_INTERFACE") or None,
        verify_tls=False
        if args.insecure
        else _as_bool(os.getenv("NETWORK_MONITOR_VERIFY_TLS"), default=True),
        ca_file=args.ca_file or os.getenv("NETWORK_MONITOR_CA_FILE") or None,
    )


async def _async_main(args: argparse.Namespace) -> None:
    agent = NetworkMonitorAgent(_config_from_args(args))
    if args.once:
        response = await agent.report_once()
        LOGGER.info("Metrics accepted: %s", response.get("accepted", True))
        return
    await agent.run_forever()


def main() -> int:
    parser = _build_parser()
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        asyncio.run(_async_main(args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        LOGGER.info("Agent stopped")
        return 0
    except (ValueError, RuntimeError) as error:
        LOGGER.error("Agent could not start: %s", error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
