"""Local network-interface traffic rate monitoring."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from dataclasses import dataclass
from time import perf_counter
from typing import Any

import psutil

from services.monitoring_service import MonitoringResult


@dataclass(frozen=True, slots=True)
class TrafficSnapshot:
    captured_at: float
    bytes_sent: int
    bytes_received: int
    packets_sent: int
    packets_received: int
    errors_in: int
    errors_out: int
    drops_in: int
    drops_out: int


class TrafficMonitor:
    def __init__(
        self,
        *,
        interface: str | None = None,
        sample_interval_seconds: float = 1.0,
    ) -> None:
        if sample_interval_seconds <= 0:
            raise ValueError("Traffic sample interval must be greater than zero")
        self.interface = interface
        self.sample_interval_seconds = float(sample_interval_seconds)

    async def check(self, device: Mapping[str, Any]) -> MonitoringResult:
        device_id = str(device.get("_id", device.get("id", "")))
        started = perf_counter()
        try:
            interface = self._select_interface()
            previous = self._read_snapshot(interface)
            await asyncio.sleep(self.sample_interval_seconds)
            current = self._read_snapshot(interface)
            metrics = self._calculate_rates(previous, current)
            metrics.update(
                {
                    "bytes_sent_total": float(current.bytes_sent),
                    "bytes_received_total": float(current.bytes_received),
                    "packets_sent_total": float(current.packets_sent),
                    "packets_received_total": float(current.packets_received),
                    "network_errors_in": float(current.errors_in),
                    "network_errors_out": float(current.errors_out),
                    "network_drops_in": float(current.drops_in),
                    "network_drops_out": float(current.drops_out),
                }
            )
            return MonitoringResult(
                device_id,
                "traffic",
                "up",
                latency_ms=(perf_counter() - started) * 1000,
                metrics=metrics,
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            return MonitoringResult(
                device_id,
                "traffic",
                "down",
                latency_ms=(perf_counter() - started) * 1000,
                error=str(error),
            )

    @staticmethod
    def _read_snapshot(interface: str) -> TrafficSnapshot:
        counters = psutil.net_io_counters(pernic=True)
        if interface not in counters:
            raise ValueError(f"Network interface '{interface}' was not found")
        stats = counters[interface]
        return TrafficSnapshot(
            captured_at=time.monotonic(),
            bytes_sent=stats.bytes_sent,
            bytes_received=stats.bytes_recv,
            packets_sent=stats.packets_sent,
            packets_received=stats.packets_recv,
            errors_in=stats.errin,
            errors_out=stats.errout,
            drops_in=stats.dropin,
            drops_out=stats.dropout,
        )

    @staticmethod
    def _calculate_rates(
        previous: TrafficSnapshot,
        current: TrafficSnapshot,
    ) -> dict[str, float]:
        elapsed = max(current.captured_at - previous.captured_at, 0.001)
        upload = max(0, current.bytes_sent - previous.bytes_sent) / elapsed
        download = max(0, current.bytes_received - previous.bytes_received) / elapsed
        return {
            "upload_bytes_per_second": float(upload),
            "download_bytes_per_second": float(download),
            "upload_mbps": float(upload * 8 / 1_000_000),
            "download_mbps": float(download * 8 / 1_000_000),
            "packets_sent_per_second": float(
                max(0, current.packets_sent - previous.packets_sent) / elapsed
            ),
            "packets_received_per_second": float(
                max(0, current.packets_received - previous.packets_received) / elapsed
            ),
        }

    def _select_interface(self) -> str:
        interfaces = psutil.net_io_counters(pernic=True)
        if self.interface:
            if self.interface not in interfaces:
                raise ValueError(f"Network interface '{self.interface}' was not found")
            return self.interface
        for name, stats in psutil.net_if_stats().items():
            if stats.isup and name in interfaces and name.lower() not in {"lo", "loopback"}:
                return name
        raise RuntimeError("No active non-loopback network interface was found")
